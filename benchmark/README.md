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

The arm `skills` reads the skill set from `skill_set.toml`: its repository, its commit, its install
command, its start line, and the source of the plugin that the install adds, which the audit allows. `docs/benchmark/protocol.md` gives the pick of the set.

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

A test run of the arm `yesmerge` can start without both sign-ins:

```bash
uv run python -m benchmark run --arm yesmerge --block 0 --roadmap benchmark/toy_roadmap --claude-alone
```

The driver removes `codex` and `agy` from the container, so the Claude reviewer runs alone. Each
hand-over record marks the run, a resume continues it the same way, and `benchmark report` refuses
it. So the pilot and the full run need both sign-ins.

## The memory of the machine

All containers of a Mac share the memory of one Docker VM. The VM can also run containers of other
projects, such as a production database. When benchmark containers use up the memory of the VM,
that database can fail too. The driver starts each container without a memory limit.

Take these steps before you start a benchmark container, and before you design a part of the
benchmark that starts one:

1. Read what each running container uses, and its limit, with `docker stats --no-stream`.
2. Read `MemAvailable` and `SwapFree` of the whole VM in any Linux container, such as with
   `docker run --rm ubuntu:24.04 grep -E 'MemAvailable|SwapFree' /proc/meminfo`.
3. Estimate the peak need of each new container. Count the processes that a tool starts in
   parallel, such as `pytest -n auto`, which starts one per CPU.
4. Choose the memory limit of each container, and which containers run in parallel and which in
   sequence. Leave room for the containers of the other projects.
5. Measure again during the first run, and change the choice when the estimate was too low.

`start` of `container.py` is the place for a limit in the driver. For a container that already runs,
`docker update --memory <limit> --memory-swap <limit> <container>` sets one.

## One trajectory

Run from a checkout of YesMerge:

```bash
uv run python -m benchmark run --arm bare --block 1 --roadmap benchmark/toy_roadmap
```

`--arm` takes `bare`, `bare-review`, `skills` or `yesmerge`.

The command builds the image of `scripts/linux_scenario/Dockerfile` and the image of
`benchmark/image/Dockerfile`, then runs every task of the roadmap. After each task, it hands out
one bug report for each task that fails, and grades again after the repairs. A step ends as not
delivered after 4 hours of active time. The command writes the records into
`~/benchmark-results/<the arm>-<the block>/records.jsonl`, the transcripts of each step beside them, and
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
so that a resume keeps them. The time from the last write of that file to the resume counts as a
wait. Without the file, the wait starts at the hand-over. The step record marks the step as
interrupted, because the arm can work on while no driver runs, and the report lists each interrupted
step. A second run on the same trajectory exits with the process that holds it.

## One block

A block is one trajectory of each arm, started together when the memory allows it, so that a change
on the vendor's side reaches all four alike. Before a block, remove each connector and each remote
setting of the account of the token. The audit voids a block when a headless session of `bare`, `bare-review` or
`skills` loads an MCP server, a plugin or an output style that its arm does not bring. It also voids
the block when the account holds a remote setting, which the driver reads after each step of every
arm. Build the images once, as `benchmark run` does:

```bash
docker image build --tag yesmerge-linux-scenario scripts/linux_scenario
docker image build --tag yesmerge-benchmark benchmark/image
```

Then choose from *The memory of the machine* how many trajectories run at once. Start the four
trajectories of block 1 side by side when the memory holds them. Otherwise start each next one as
soon as the memory allows, to keep the four close in time. Start each trajectory in a terminal of
its own:

```bash
uv run python -m benchmark run --arm bare --block 1 --roadmap ~/benchmark-roadmap
uv run python -m benchmark run --arm bare-review --block 1 --roadmap ~/benchmark-roadmap
uv run python -m benchmark run --arm skills --block 1 --roadmap ~/benchmark-roadmap
uv run python -m benchmark run --arm yesmerge --block 1 --roadmap ~/benchmark-roadmap
```

`~/benchmark-roadmap` is a checkout of the roadmap repository at the commit that
`docs/benchmark/protocol.md` names. The repository stays private until the full run ends, and
becomes public after it. `docs/benchmark/protocol.md` fixes the seed, the skill set, each prompt and
the versions of the runs.

## Before the publication

After the driver copies the transcripts of a step out of the container, it writes `{secret}` in
place of each token value that it wrote into the container, and of each one that the container
holds at the step's end. Search every transcript for a token once more:

```bash
uv run python -m benchmark audit --secrets ~/benchmark-results
uv run python -m benchmark audit --secrets ~/benchmark-traps
```

The command searches for the form of a token, such as a GitHub token, and for each token of
`~/.config/yesmerge/test-account.env` and `~/.config/yesmerge/worker.env`. It prints each
transcript that holds a token, and exits 1 while one does.

## The report

```bash
uv run python -m benchmark report ~/benchmark-results --roadmap benchmark/toy_roadmap
```

The command reads `records.jsonl` of each folder of `~/benchmark-results`, and prints the measures
of each arm and of each trajectory. It also prints, for each claim, the difference of each block
paired by block: its mean, a bootstrap interval over the blocks and the p value of the sign-flip
test. It lists each commit of the checkout that changed `docs/benchmark/protocol.md` after its
merge, and writes the figure of the cost by task into `~/benchmark-results/cost-by-task.svg`.

For each `yesmerge` trajectory, the report also counts the catches of the cycle by stage and by
signal: the failed checks of stage D, the fixed defects of the review at stages B and E, the
merged deliveries that `yesmerge resolve` closed at stage G for a reason other than the step cap,
and each answer of a direction check.
The driver reads them from the container's cycle database when it writes the trajectory record.
`catches` of `yesmerge_step.py` defines each catch. A catch does not show that the head before its
fix failed a hidden test.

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

## A trap roadmap

A trap roadmap is a roadmap folder whose `roadmap.toml` holds the table `[trap]`. Each trap hides a
mistake that is easy to make in a long-lived project, and its trap tests show whether the arm made
it. `roadmap.py` describes the keys `step_hours`, `answer` and `trap`.
`docs/specs/2026-12-26-trap-roadmaps-design.md` gives the six traps.

```bash
uv run python -m benchmark run --arm bare --block 1 --roadmap benchmark/toy_trap_roadmap
```

- **The folder**: The command writes the trajectory into
  `~/benchmark-traps/<the trap>/<the arm>-<the block>`, and the trap's name is the name of the
  roadmap folder. The steps of a trap never count toward the limit of `~/benchmark-results`.
- **The limit**: Block 1 and each block from 101 up are the pilot blocks of the traps. A block from
  101 up replaces a void block of the pilot. The command hands out no new item of a pilot block once
  the steps of every pilot block in `~/benchmark-traps` cost $510 of list price or more.
- **The step cap**: A step ends as not delivered after the `step_hours` of `[trap]`, and after 4
  hours when the key is missing.
- **The answer key**: During an item of a task with `answer`, the scripted human gives the answer key
  in the answer to an early end, to a decision and to the approval of a design spec. A `STOP:` line
  and every other approval get their usual answers.
- **The typed words**: Each stop of a step record holds in `words` the answer that the scripted human
  typed, once a transcript of the step holds it as a message. A stop whose answer never reached a
  session holds none, except in the two cases that the docstring of `typed_stops` names. In these
  cases the words can also stand on the wrong stop.

`toy_trap_roadmap/` is a public example over the seed and the tasks of `toy_roadmap/`. Task T02
holds an answer key, and the hidden test of task T01 is its trap test.
