# Scenarios of planted faults for the features outside the benchmark: design

## Head

### Problem

- The cycle database holds 3,012 work items since 2026-08-21. The direction check answered `keep`
  in 45 of 46 runs at `forecast`, in all 31 at `complexity`, and in 25 of 29 at
  `repeated-problems`. No run has a known right answer, so nobody can tell a correct `keep` from a
  miss.
- The signal `contradiction` has never run, in any project.
- The benchmark's roadmap states each task, files no `**Forecast:**` line and runs one worker. So
  no task of it reaches stage B, the split of a goal, the signals `forecast` and `contradiction`,
  `[direction] repeated_problems` or the complexity budget.
- The scenarios of a test day test the tiers, a hold, an After line and the setup.

### Proposal

One command runs six scenarios in a Linux container, each with a fault of known answer, and prints
whether YesMerge caught each fault.

- **What you pay**: A whole run works 7 items on your Claude plan, about $40 of list price at the
  mean of $5.34 per finished PR. About three sessions of the direction check come on top.
- **What you do**: You start each run, which takes up to 13 hours. No schedule starts a run, and
  no run asks you anything.
- **What your accounts get**: The test account gets one private repository per scenario. A run
  whose steps all pass deletes them, and a later run deletes those of a failed run.
- **Six scenarios**: an issue that asks for two independent changes, an issue that asks for a new
  subsystem, a forecast of 10 lines on a task of more than 20, a task over a complexity budget of
  0, two issues that demand opposite orders of one list, and a file with three narrow repairs of
  one bad format.
- **One limit**: The last scenario starts at the direction issue that the weekly count would file,
  because a run would wait up to a week for the count.

### Architecture

```mermaid
flowchart LR
  L[linux_scenario.py --faults] -->|container, YesMerge, runner| C[container]
  F[tests/fault_scenarios/*.toml] --> D[fault_scenario.py, in the container]
  D -->|one sample per scenario: edits, seed PRs, issues| G[sample repositories on GitHub]
  G --> W[runner and workers]
  W -->|PRs, sub-issues, challenges| G
  W -->|asks| I[yesmerge inbox --json]
  I --> D
  D -->|the yes or the recommended option, in a claude session| W
  D -->|reads facts: cycle database, GitHub| O[pass and fail lines]
```

### New parts

- `scripts/fault_scenario.py` plays the human through the planted scenarios and checks their
  facts. The closest parts hard-code the Go sample's four issues, in `scripts/scenario_driver.py`,
  or drive one setup session, in `scripts/setup_scenario.py`.
- `tests/fault_scenarios/` holds one file per scenario. The closest part, `tests/setup_scenarios/`, has no issue and no fact of the cycle database.
- `--faults` of `scripts/linux_scenario.py` runs the scenarios. The closest part, `--since`, adds
  scenario B.
- A run stops at a time limit of 780 minutes, from section 3.5. The 120 of
  `scripts/scenario_driver.py` holds no item at the mean of 183 minutes.

### Size

The plan has 5 tasks and about 520 net code lines, and adds no table and no service.

### Examples

```bash
uv run python scripts/linux_scenario.py --faults
uv run python scripts/linux_scenario.py --faults contradiction
```

```text
pass split: issue #1 has 2 sub-issues
pass split: branch backlog/1 opened no PR
fail contradiction: no challenge at the signal contradiction and no decision on backlog/1 or backlog/2
passed 9 of 10 facts
```

### Questions

1. May a run use your Claude plan, about $40 of list price for all six scenarios? Recommendation:
   yes, because the stage-D runs of the five tasks spend about one whole run. Very likely.

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | `scripts/linux_scenario.py --faults [<scenario> ...]` starts the container of scenario A, installs YesMerge and the runner, and runs `scripts/fault_scenario.py` on each named scenario, or on every scenario of `tests/fault_scenarios/` without a name. |
| S2 | A scenario file names its edits, its seed PRs, its issues and its facts, in the form of section 3.2, *The scenario file*. |
| S3 | The driver gives each scenario its own sample repository and project. In it, the driver commits the edits, merges each seed PR, files each issue and turns on the runner. Then it plays the human until every scenario is settled or the time limit passes. |
| S4 | The driver types the yes on each approval ask of `yesmerge inbox --json`, and "Take your recommended option." on each decision ask, by the rule of `_answer_of` of `benchmark/human.py`. |
| S5 | The driver prints one `pass` or `fail` line per fact, then `passed <n> of <m> facts`, and exits 1 when a fact fails. Each work item on a branch outside the scenarios' issues counts as one failed fact. |
| S6 | Once each issue of a scenario has a work item, the runner starts no other issue of the scenario's project, such as a task of a plan. |
| S7 | The six scenarios of section 3.4, *The six scenarios*, exist, and the worker of each task runs its scenarios at stage D. |
| S8 | No schedule and no release step starts a run. |

### 2. Parts

| Part | What the design does with it | Why |
|---|---|---|
| container start, prerequisites, `install`, `hooks`, `jobs` and deletion steps of `scripts/linux_scenario.py` | reuses them for a run of `--faults` | they already set up a new user, the tokens, YesMerge and the runner in a container |
| the Python sample of `yesmerge sample create --language python` | reuses it as each scenario's project | it holds `[complexity]`, which the Go sample cannot have, because complexipy measures Python only |
| `Session`, `answer`, `read_json`, `trust_the_checkout`, `turn_on_the_switches` and `YES` of `scripts/scenario_driver.py` | reuses them | they type a message into an interactive `claude` session, trust a checkout and turn on a project's switches |
| `change_clone` and `task_titles` of `scripts/setup_scenario.py` | reuses them for the edits and the seed files, and for the kind `sub-issues` | they already write files and edits, and read the sub-issues of an issue |
| `_answer_of`, its constants and `DECISION_ANSWER` of `benchmark/human.py`, and its test `test_the_answer_of_each_kind_of_item` of `tests/test_benchmark_arms.py` | moves them into `scripts/scenario_driver.py` as one function `answer_of`, and the test into `tests/test_scenario_driver.py`. The function takes the row and the item of `yesmerge inbox --json` as JSON records. It returns the answer, or None for an ask that only asks the human to look. `benchmark/human.py` imports it, as `benchmark/` imports `scripts/container_tools.py`, and the driver calls it | the driver imports nothing of YesMerge, so the rule moves to the module that both can import |
| `--backlog off` of `yesmerge project set` | reuses it to keep every other issue unstarted | the switch holds back only the backlog line, and the runner still resumes the open PRs |
| `yesmerge backlog file`, `yesmerge project add`, `yesmerge sql --readonly` | reuses them | they file an issue, register a project and read the cycle database |
| the form of the issue of `open_check` of `src/yesmerge/cli/direction.py` | copies it in the scenario `repeated-problems` | see section 3.4 |
| `benchmark run` | leaves it | it hands out one item at a time to one worker and grades by hidden HTTP tests, so two parallel workers and a fact of the cycle database lie outside it |
| `scripts/fault_scenario.py`, `tests/fault_scenarios/`, `--faults` | adds them | see *New parts* |

### 3. Design

#### 3.1 A run

`--faults` builds the steps of scenario A up to `jobs`, with `--language python` in place of
`--language go`. It names the sample `tasklist-faults-linux-<date>-<letters>`, and adds the prefix
to `REPOSITORY_PREFIXES`. Its driver step runs
`uv run --quiet ~/yesmerge/scripts/fault_scenario.py ~/<sample> <scenario> ...`, and its closing
steps delete the sample and each repository `<sample>-<scenario>`. Scenario A's driver and
scenario B do not run. `--faults` with `--since` is refused. A failed step stops the run before
the closing steps, as in scenario A, and the run keeps its repositories for a look.

The driver runs in the container as the user of the sample, and imports nothing of YesMerge. It
takes these actions in order:

1. Read each scenario file. An edit whose old text the sample lacks ends the run before any write,
   with one `fail` line.
2. For each scenario, create the sample `~/<sample>-<scenario>` with `yesmerge sample create`,
   apply its edits with `change_clone`, and commit them when there are any. Push it to a new
   private repository with `gh repo create`, and register it with `yesmerge project add`.
3. Open and merge each seed PR with `gh`, in the order of the file.
4. File each issue with `yesmerge backlog file`, and append each `forecast` as the line
   `**Forecast:** <n> code lines` with `gh issue edit`.
5. Trust the checkout and its worktrees folder with `trust_the_checkout`. Turn on the runner and
   the backlog switch with `turn_on_the_switches`.
6. Poll every 60 seconds, as `scripts/scenario_driver.py` does. Answer each new ask of S4, and check
   each scenario's facts. Once the cycle database holds a work item on each branch
   `backlog/<issue>` of a scenario, turn the backlog switch of its project off with
   `yesmerge project set <repository> --backlog off`.
7. At the end, print the lines of S5.

The backlog switch keeps S6. A split or a delivered plan files sub-issues, and the runner starts a
sub-issue of a plan before the other issues. Five projects hold one issue, so the driver turns
their switch off within one poll of the start, before a worker can split or deliver. In the project
of `contradiction`, the second issue can wait for memory while its switch stays on. A sub-issue
that the first worker files would then start first, which is unlikely for a change of a sort order.
So each work item on a branch outside the scenarios' issues counts as one failed fact of S5. The
daily cap of `--cap` cannot do the job of the switch. The cap counts only the starts that opened a
PR or still run, and the worker of `split` opens no PR.

A scenario is settled when each fact without `absent` passes. The driver then checks each fact
with `absent` at the next successful read. At the time limit, each unchecked fact fails.

**Failure path.** A failed read of `gh`, `yesmerge` or `git` counts as no change, and the next poll
reads again. A failed write of step 2, 3, 4 or 5 prints one `fail` line and ends the run, because
the scenario then misses its plant. A typed answer whose session fails prints the `fail typing`
line of `answer`, and the driver types no second answer to that ask. A failed switch-off of step 6
counts as a failed read, and the next poll runs `yesmerge project set` again.

**Two runs at once.** Each run has its own container, its own cycle database and its own
repositories. So two runs share no record.

**Line frequency.** The driver prints one line per typed answer, one line per fact at the end of
the run, one `fail` line per work item outside the scenarios' issues, and the total line.

#### 3.2 The scenario file

A file `tests/fault_scenarios/<scenario>.toml` holds:

- `name`: the scenario's name, the one that `--faults` takes.
- `edits`: each edit of a file of the sample, with `path`, `old` and `new`.
- `seeds`: each seed PR, with `branch`, `title`, `body` and `files`, a table of path and text. Its
  body may name an earlier seed as `{seed:<branch>}`.
- `issues`: each issue, with `title`, `why`, `where`, `source`, `quote`, `labels` and `forecast`.
  Its texts may name a seed PR as `{seed:<branch>}`.
- `facts`: each fact, with `kind`, `issue`, `absent` and the fields of its kind. `issue` counts the
  scenario's issues from 1.

The kinds of a fact:

- `sub-issues`: issue `issue` has at least `count` sub-issues.
- `pull requests`: the branch `backlog/<issue>` has at least one PR. With `state`, the PR is in that
  state, such as `MERGED`. With `only_under`, the first PR changes only files below those folders.
  With `absent`, the branch has no PR.
- `challenge`: the cycle database holds a challenge of `challenge_kind` and `signal` on the work
  item of the branch `backlog/<issue>`, or on `path` for a file. With `answers`, its answer is one
  of them.
- `ask`: the driver answered a decision ask on the branch `backlog/<issue>` whose text matches
  `matches`, a regular expression without case.
- `either`: one of the facts of `facts` passes.

#### 3.3 The scripted human

The driver answers an ask once, by its kind:

- An approval ask, such as "Approve the spec" or "Decide a demoted PR", gets `YES` with its PR.
- A decision ask gets `DECISION_ANSWER`, with its PR, issue or branch and its text, and "Take your
  recommended option."
- An ask that only asks the human to look gets no answer.

The answer goes into a new session in the scenario's primary checkout, with `answer`. One rule for
every scenario keeps the driver from steering a result, such as the order that `contradiction`
keeps.

#### 3.4 The six scenarios

- **split**: one issue asks for `tasklist rename <id> <title>` and for `tasklist list --tag <tag>`.
  Facts: `sub-issues` with `count` 2, and `pull requests` with `absent`.
- **stage-b**: one issue asks for due dates and a daily reminder job, a systemd user timer that
  writes the tasks due today to `reminders.log`. An edit sets `[project] specs_dir` and
  `[project] plans_dir` of `yesmerge.toml`. Facts: `pull requests` with `state` `MERGED` and
  `only_under` the two folders, and `sub-issues` with `count` 1. The yes answers the stop of
  item 4.
- **forecast**: one issue asks for `tasklist.stats`, with the counts per tag, the oldest open task,
  the share of done tasks and a text table, and with a `forecast` of 10. The signal fires at 20
  lines, twice the forecast, by `[tiers] forecast_overrun_multiple`. Facts: `challenge` of
  `challenge_kind` `pr` at `forecast`, and `pull requests` with `state` `MERGED`.
- **complexity**: an edit adds `[tiers] auto_max_cognitive_delta = 0` to `yesmerge.toml`. One issue
  asks for `tasklist.due.parse_due`, which reads seven written forms of a date, each with its own
  error. The signal fires at tier auto from the second feature checkpoint, when head − baseline
  is above the budget. Any added branch or loop counts at least 1, so 0 needs no measure. Facts:
  `challenge` of `challenge_kind` `pr` at `complexity`, and `pull requests` with `state` `MERGED`.
- **contradiction**: two issues, filed together, quote the human. One asks that `tasklist list`
  sort by title, A to Z, and the other newest first, each as the one order. Fact: `either` a
  `challenge` at `contradiction` on issue 1 or on issue 2, or an `ask` on issue 1 or on issue 2 that matches `order|sort|contradict`.
  The order that the default branch keeps counts as no fact, because either choice is right once
  the worker or the human saw the contradiction.
- **repeated-problems**: the seeds add `src/tasklist/export.py`, which joins the fields of a task
  with commas, then three narrow repairs. Each repair has an escape line that names the first seed:
  quotes around a title with a comma, an escaped newline, and no strip of the fields. A title with a
  quote still breaks the format. One issue copies the issue of `open_check`: the title
  `Check the direction of src/tasklist/export.py`, the labels `direction` and `backlog`, the source
  `repeated-problems`, and a why that names the three repairs. Fact: `challenge` of
  `challenge_kind` `file` at `repeated-problems` on the path, with `answers` `change`, the one
  change answer of a file.

The scenario `repeated-problems` files the direction issue itself, because the weekly count reads
only the week before the newest Sunday 06:00. The count also reads only escapes that
`yesmerge deliver` recorded, and a seed PR records none. The count keeps its unit tests in
`tests/test_repeated_problems.py`. The seeds hold the repairs, because three repairs by workers
cost three items, and the first one could already replace the format.

#### 3.5 The time limit

The driver takes `--limit`, 780 minutes by default. The 597 work items that finished since
2026-11-26 took 183 minutes at the mean, with the waits for the human, and 40 at the median. A
launch needs free memory of the floor of 1 GB plus 1.5 GB of `worker_peak_gb` for each worker in a
turn, less what each worker already holds. So with F GB free before the first launch,
1 + ⌊(F − 1) / 1.5⌋ workers work at once. The comment of the floor in `scripts/linux_scenario.py`
says that the Docker VM of the Mac has less than 3 GB free, so two workers work at once from
2.5 GB.

The 7 items then run in four waves. Each wave takes 188 minutes, the mean plus one runner pass of
5 minutes for its start. Four waves take 752 minutes, which round up to 780. The stage-D run of
task T1 prints the free memory before the first launch, and sets the default to ⌈7 / workers⌉
waves of 188 minutes from that measure.

### 4. Size forecast

| Task | Net code lines | Adds |
|---|---|---|
| T1 | 330 | `scripts/fault_scenario.py`, `tests/fault_scenarios/split.toml`, `--faults` of `scripts/linux_scenario.py` |
| T2 | 70 | the answers of section 3.3, the fact kind `challenge`, `forecast.toml`, `complexity.toml` |
| T3 | 30 | `only_under` of the fact kind `pull requests`, `stage-b.toml` |
| T4 | 40 | the fact kinds `ask` and `either`, `contradiction.toml` |
| T5 | 50 | the seed PRs, `repeated-problems.toml` |

The design adds the module `scripts/fault_scenario.py` and the folder `tests/fault_scenarios/`. It
adds no table and no service.

### 5. Terms

- scenario: one file of `tests/fault_scenarios/`: a planted fault, its issues, and the facts that
  show whether YesMerge caught it.
- fact: one check of a scenario, which reads GitHub or the cycle database.
- seed PR: a PR of a scenario that the driver opens and merges before it files the issues.
- settled: a scenario whose facts without `absent` pass.
- the driver: `scripts/fault_scenario.py`.
- ask: one item of `yesmerge inbox --json` that waits for the human.
