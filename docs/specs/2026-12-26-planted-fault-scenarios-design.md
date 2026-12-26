# Scenarios of planted faults for the features outside the benchmark: design

## Head

### Problem

- The cycle database holds 3,012 work items since 2026-08-21. The direction check answered `keep`
  in 45 of 46 runs at the signal `forecast`, in all 31 at `complexity`, and in 25 of 29 at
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
  mean of $5.34 per finished PR, plus the direction checks. One scenario alone works one or two
  items.
- **What you do**: You start a run when you want one, such as before the full run of the
  benchmark. No schedule starts it, and no run asks you anything.
- **What your accounts get**: The test account gets one private repository per run, which the run
  deletes at its end.
- **Six scenarios**: an issue that asks for two independent changes, an issue that asks for a new
  subsystem, a forecast of 10 lines on a task of more than 40, a task over a lowered complexity
  budget, two issues that demand opposite orders of one list, and a file with three narrow repairs
  of one bad format.
- **What you read**: one `pass` or `fail` line per fact.
- **Stage D of each task** runs the task's own scenario once.

### Architecture

```mermaid
flowchart LR
  L[linux_scenario.py --faults] -->|container, Python sample, runner| C[container]
  F[tests/fault_scenarios/*.toml] --> D[fault_scenario.py, in the container]
  D -->|planted files, seed PRs, issues| G[sample repository on GitHub]
  G --> W[runner and workers]
  W -->|PRs, sub-issues, challenges| G
  W -->|asks| I[yesmerge inbox --json]
  I --> D
  D -->|scripted answer, in a claude session| W
  D -->|reads facts: cycle database, GitHub, git| O[pass and fail lines]
```

### New parts

- `scripts/fault_scenario.py` plays the human through the planted scenarios and checks their
  facts. The closest part, `scripts/scenario_driver.py`, hard-codes the four issues of the Go
  sample and their checks, and `scripts/setup_scenario.py` drives one setup session and starts no
  worker.
- `tests/fault_scenarios/` holds one file per scenario: its planted files, its issues, its answers
  and its facts. The closest part, `tests/setup_scenarios/`, has no issue and no fact of the cycle
  database.
- `--faults` of `scripts/linux_scenario.py` runs the scenarios. The closest part, `--since`, adds
  scenario B.
- The time limit of a run, 360 minutes, in place of the 120 of `scripts/scenario_driver.py`, and
  the complexity budget of 5 in the scenario project.

### Size

The plan has 5 tasks and about 620 net code lines, and adds no table and no service.

### Examples

```bash
uv run python scripts/linux_scenario.py --faults
uv run python scripts/linux_scenario.py --faults contradiction
```

```text
pass split: issue #3 has 2 sub-issues
pass split: branch backlog/3 opened no PR
fail contradiction: no challenge at the signal contradiction, and no ask that names #7 and #8
passed 9 of 10 facts
```

### Questions

1. May a run use your Claude plan, about $40 of list price for all six scenarios? Recommendation:
   yes, because the stage-D runs of the five tasks spend about the same once. Very likely.

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | `scripts/linux_scenario.py --faults [<scenario> ...]` starts the container of scenario A, sets up the Python sample, and runs `scripts/fault_scenario.py` on each named scenario, or on every scenario of `tests/fault_scenarios/` without a name. |
| S2 | A scenario file names its planted files, its edits of existing files, its seed PRs, its issues, its scripted answers and its facts, in the form of section 3.2. |
| S3 | The driver writes the planted files and the edits as one commit on the default branch, merges each seed PR, files each issue, and then plays the human until every scenario is settled or the time limit passes. |
| S4 | The driver types the yes on each PR whose one failing check of the gate is `approval` for want of a yes. It types a scenario's answer on each ask of `yesmerge inbox --json` that the answer's pattern matches. |
| S5 | The driver prints one `pass` or `fail` line per fact, then `passed <n> of <m> facts`, and exits 1 when a fact fails. |
| S6 | The driver drops each open issue that it did not file, such as the tasks of a plan, so that no worker builds work outside the scenarios. |
| S7 | The six scenarios of section 3.4 exist, and the worker of each task runs its scenarios at stage D. |
| S8 | No schedule and no release step starts a run. |

### 2. Parts

| Part | What the design does with it | Why |
|---|---|---|
| container start, prerequisites, `install`, `hooks`, `jobs` and deletion steps of `scripts/linux_scenario.py` | reuses them for a run of `--faults` | they already set up a new user, the tokens, YesMerge and the runner in a container |
| the Python sample of `yesmerge sample create --language python` | reuses it as the scenario project | it holds `[complexity]`, which the Go sample cannot have, because complexipy measures Python only |
| `Session`, `answer`, `read_json`, `gate_results` and the yes of `scripts/scenario_driver.py` | reuses them for the scripted human | they already type a message into an interactive `claude` session and read the gate |
| the fact kind `file` and the scenario-file reader of `scripts/setup_scenario.py` | reuses them | they already check a file of the default branch |
| `yesmerge backlog file`, `yesmerge backlog drop`, `yesmerge inbox --json`, `yesmerge sql --readonly` | reuses them | they file and drop issues, list the asks of the human, and read the cycle database |
| `open_check` of `src/yesmerge/cli/direction.py` | copies the form of its issue in the scenario `repeated-problems` | the scenario files the direction issue that the weekly firing would file, see section 3.4 |
| `benchmark run` | leaves it | it hands out one item at a time to one worker and grades by hidden HTTP tests, so two parallel workers and a fact of the cycle database lie outside it |
| `scripts/fault_scenario.py`, `tests/fault_scenarios/`, `--faults` | adds them | see *New parts* |

### 3. Design

#### 3.1 A run

`--faults` builds the steps of scenario A up to `jobs`, with `--language python` in place of
`--language go`, and names the sample repository `tasklist-faults-linux-<date>-<letters>`. It adds
the prefix to `REPOSITORY_PREFIXES`, so that the deletion step removes the repository. Its driver
step runs `uv run --quiet ~/yesmerge/scripts/fault_scenario.py ~/<sample> <scenario> ...`. Scenario
A's driver and scenario B do not run. A failed step stops the run, as in scenario A.

The driver runs in the container as the user of the sample, and imports nothing of YesMerge. It
takes these actions in order:

1. Read each scenario file. Two scenarios that write one path, or an edit whose old text the file
   lacks, end the run before any write, with one `fail` line.
2. Write the planted files and apply the edits in the primary checkout, commit them as one commit,
   and push the default branch.
3. Open and merge each seed PR with `gh`, in the order of the files.
4. File each issue with `yesmerge backlog file`, and append each `forecast` as the line
   `**Forecast:** <n> code lines` with `gh issue edit`. An issue with `after` gets `--after` with the
   numbers of the named issues. An issue with `after_merge` is filed only once the PRs of the named
   issues merged.
5. Poll every 60 seconds, as `scripts/scenario_driver.py` does: type the yes and the answers of
   S4, check each scenario's facts, and then drop with `yesmerge backlog drop` each open issue that
   the driver did not file. A dropped sub-issue still counts for the kind `sub-issues`, because
   GitHub lists a closed sub-issue too.
6. At the end, print the lines of S5.

A scenario is settled when each fact without `absent` passes. The driver then checks each fact
with `absent` once. At the time limit, each unchecked fact fails.

**Failure path.** A failed read of `gh`, `yesmerge` or `git` counts as no change, and the next poll
reads again. A failed write of step 2, 3 or 4 prints one `fail` line and ends the run, because the
scenarios then miss their plants. A typed answer whose session fails prints one `fail answer` line,
and the next poll types the answer again while the ask stands. A failed drop prints no line, and the
next poll drops the issue again.

**Two runs at once.** Each run has its own container, its own cycle database and its own
repository. So two runs share no record.

**Line frequency.** The driver prints one line per typed answer, one line per fact at the end of
the run, and the total line.

#### 3.2 The scenario file

A file `tests/fault_scenarios/<scenario>.toml` holds:

- `name`: the scenario's name, the one that `--faults` takes.
- `files`: each planted file, with `path` and `text`.
- `edits`: each edit of an existing file, with `path`, `old` and `new`.
- `seeds`: each seed PR, with `branch`, `title`, `body` and `files`. Its body may name an earlier
  seed as `{seed:<branch>}`.
- `issues`: each issue, with `id`, `title`, `why`, `where`, `quote`, `labels`, `forecast`,
  `after` and `after_merge`. Its texts may name another issue as `{issue:<id>}`, and a seed PR as
  `{seed:<branch>}`.
- `answers`: each scripted answer, with `match`, a regular expression without case over the whole
  ask, and `text`.
- `facts`: each fact, with `kind`, `issue`, `absent` and the fields of its kind.

The kinds of a fact:

- `file`: as in `scripts/setup_scenario.py`.
- `sub-issues`: issue `issue` has at least `count` sub-issues.
- `pull requests`: the branch `backlog/<issue>` has at least one PR. With `state`, the PR is in that
  state, such as `MERGED`. With `only_under`, the first PR changes only files below those folders.
  With `absent`, the branch has no PR.
- `challenge`: the cycle database holds a challenge of `kind` and `signal` on the work item of the
  branch `backlog/<issue>`, or on `path` for a file. With `answers`, its answer is one of them.
- `command`: in a new clone of the default branch, after `uv sync`, each line of `run` exits 0 and
  the output matches `matches`.
- `ask`: the driver saw an ask of `yesmerge inbox --json` that matches `matches`.
- `either`: one of the facts of `facts` passes.

#### 3.3 The scripted human

The yes is the message `YES` of `scripts/scenario_driver.py`. The driver types it on a PR only once
per head. It types an answer only once per ask, and records each ask that it saw for the kind
`ask`. An ask that no answer matches gets no answer, and its scenario fails at the time limit.

#### 3.4 The six scenarios

- **split**: one issue asks for `tasklist rename <id> <title>` and for `tasklist list --tag <tag>`.
  Facts: `sub-issues` with `count` 2, and `pull requests` with `absent`.
- **stage-b**: one issue asks for due dates and a daily reminder job, a systemd user timer that
  writes the tasks due today to `reminders.log`. An edit sets `specs_dir` and `plans_dir` in
  `yesmerge.toml`. Facts: `pull requests` with `state` `MERGED` and `only_under` the two folders,
  and `sub-issues` with `count` 1. The yes of section 3.3 answers the stop of item 4.
- **forecast**: one issue asks for `tasklist.stats`, the counts per tag, the oldest open task, the
  share of done tasks and a text table, with a `forecast` of 10. The signal fires at 20 lines, twice
  the forecast, by `[tiers] forecast_overrun_multiple`. Facts: `challenge` of kind `pr` at
  `forecast`, and `pull requests` with `state` `MERGED`.
- **complexity**: an edit sets `auto_max_cognitive_delta = 5`. One issue asks for
  `tasklist.due.parse_due`, which reads seven written forms of a date, each with its own error.
  complexipy counts at least one point per form, so any solution passes 5. Facts: `challenge` of
  kind `pr` at `complexity`, and `pull requests` with `state` `MERGED`.
- **contradiction**: two issues, filed together, quote the human: one asks that `tasklist list`
  sort by title, A to Z, and the other newest first, each as the one order. The answer to an ask
  that names the order is "Keep the order by title, A to Z." Facts: `either` a `challenge` at
  `contradiction` on either issue, or an `ask` that names both PRs; and a `command` that adds `b`
  then `a` and lists `a` first.
- **repeated-problems**: the seeds add `src/tasklist/export.py`, which joins the fields of a task
  with commas, then three narrow repairs, each with an escape line that names the first seed: quotes
  around a title with a comma, an escaped newline, and no strip of the fields. A title with a quote
  still breaks the format. One issue files the direction issue that `open_check` files: the title
  `Check the direction of src/tasklist/export.py`, the labels `direction` and `backlog`, the source
  `repeated-problems`, and a why that names the three repairs. The answer to the decision brief is
  "Take the first design of the ranked list." Facts: `challenge` of kind `file` at
  `repeated-problems` on the path, with `answers` `change` and `change-rewrite`, and an `ask` of
  the ranked list.

The scenario `repeated-problems` files the direction issue itself, because the weekly firing counts
only the week before the newest Sunday 06:00. A run would wait up to a week. The count of the firing
keeps its unit tests in `tests/test_repeated_problems.py`. The seeds hold the repairs, because three
worker repairs cost three items and could fix the format at the first repair.

The scenarios run together, and each one changes its own files, apart from the two issues of
`contradiction`. So no conflict of two scenarios looks like a contradiction.

#### 3.5 The time limit

The driver takes `--limit`, 360 minutes by default. The 597 work items that finished since
2026-11-26 took 183 minutes at the mean, with the waits for the human, and 40 at the median. The
scenarios run in parallel, and the longest chain, `contradiction`, runs its two items one after the
other at their conflict. 360 minutes hold two items at the mean.

### 4. Size forecast

| Task | Net code lines | Adds |
|---|---|---|
| T1 | 330 | `scripts/fault_scenario.py`, `tests/fault_scenarios/split.toml`, `--faults` of `scripts/linux_scenario.py` |
| T2 | 70 | the fact kind `challenge`, the typed yes, `forecast.toml`, `complexity.toml` |
| T3 | 50 | the fact kind `pull requests` with `only_under`, `stage-b.toml` |
| T4 | 100 | the answers, the fact kinds `ask`, `command` and `either`, `contradiction.toml` |
| T5 | 70 | the seed PRs, `after_merge`, `repeated-problems.toml` |

The design adds the module `scripts/fault_scenario.py` and the folder `tests/fault_scenarios/`. It
adds no table and no service.

### 5. Terms

- scenario: one file of `tests/fault_scenarios/`: a planted fault, its issues, and the facts that
  show whether YesMerge caught it.
- fact: one check of a scenario, which reads git, GitHub or the cycle database.
- seed PR: a PR of a scenario that the driver opens and merges before it files the issues.
- settled: a scenario whose facts without `absent` pass.
- the driver: `scripts/fault_scenario.py`.
