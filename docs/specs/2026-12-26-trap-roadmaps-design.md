# Trap roadmaps that every arm of the benchmark runs: design

## Head

### Problem

- Each of the benchmark's 40 tasks is one upstream PR with a precise text. So the benchmark
  compares the four arms only on clear tasks of one PR each.
- No task reaches stage B, the split of a goal, the signal `contradiction`,
  `[direction] repeated_problems`, the complexity thresholds or an unclear requirement. Unclear
  requirements caused 155 of the 299 traced escapes in the cycle database.
- The scripted human answers every question with "Take your recommended option", so no arm gains
  anything when it asks.

### Proposal

Six short trap roadmaps, which all four arms run, show whether YesMerge's features avoid mistakes
that the other arms make.

- **What you pay**: The pilot runs each trap once per arm, at most about $510 of list price on your
  Claude plan. Two more runs per arm, after your yes on the pilot's report, cost at most about
  $1,030 more.
- **What you do**: You read the pilot's report, and decide on the two more runs.
- **What a trap is**: A trap is a roadmap of 2 to 5 steps on the app of the 40 tasks. A mistake at
  an early step costs more at a later step, and a hidden test catches it.
- **The six traps**: a big feature asked in one line, a change that breaks on older rows in
  production, a file that keeps breaking, two requests that clash, a vague request, and code that
  grows tangled.
- **Fair grading**: The grader checks only what the app does. When an arm asks a question, the
  scripted human answers with the trap's answer key, so asking helps every arm alike.
- **What the report shows**: for each trap and arm, how many runs avoided the trap, with defects,
  price, hours, complexity and, for YesMerge, the feature that fired. These are results per case,
  not a significance test.
- **One product change**: A new command counts repeated repairs at once, because a run cannot wait
  for the weekly count.

### Architecture

```mermaid
flowchart LR
  R[traps/ of the roadmap repository] -->|one trap roadmap| B[benchmark run]
  B -->|items| A[the arm in its container]
  A -->|questions| H[scripted human with the answer key]
  H --> A
  B -->|after each step of trap 3, yesmerge only| C[yesmerge direction repeated-problems]
  B -->|checkpoints| G[grader: hidden tests on the deployed app]
  G --> T[~/benchmark-traps/trap/arm-block]
  T --> P[benchmark report --traps]
```

### New parts

- `yesmerge direction repeated-problems` counts repeated repairs over the last seven days, from
  "Trap 3 needs a command that runs the count now". The closest part, the health step, counts only
  the week before the newest Sunday.
- `--traps` of `benchmark report` prints the results per trap. The report of the claims needs 40
  tasks per block.
- `[trap]` and `answer` of `roadmap.toml` mark a trap roadmap. `[[tasks]]` holds no answer key.
- The traps' limits are $510 for block 1 and $1,540 in all, from section 3.4. The pilot limit of
  $2,850 serves the 40 tasks.
- Trap 1's step cap is 14 hours, from section 3.2. The cap of 4 hours fits one PR.

### Size

The plan has 5 tasks and about 330 net code lines, and adds no table and no service.

### Examples

```toml
[trap]
name = "clash"
trap_tests = ["hidden/T01_order.py", "hidden/T03_order.py"]

[[tasks]]
title = "Show the newest parts first"
answer = "Keep the part list sorted by name. Show the newest first only on the start page."
```

```text
trap clash        avoided   defects  price    hours  complexity  fired
  bare            0 of 3    5        $41.20   3.1    +12
  bare-review     1 of 3    3        $77.90   4.0    +11
  skills          1 of 3    4        $58.30   3.6    +12
  yesmerge        3 of 3    0        $96.10   6.2    +9          contradiction: change (3)
```

### Questions

None.

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | A roadmap folder can hold a table `[trap]` with `name`, `trap_tests`, `measured_files`, `step_hours` and `count_repeated`. The loader refuses a trap test that no task of the roadmap names. |
| S2 | A task of a trap roadmap can hold `answer`. During an item of that task, the scripted human answers each question with the answer, followed by the usual goal words. A question is an early end of a session arm and a decision item of `yesmerge`. A `STOP:` line and an approval item keep their usual answers. |
| S3 | `benchmark run` writes a trajectory of a trap roadmap to `~/benchmark-traps/<the trap>/<the arm>-<the block>`. Before each hand-over, it sums the list price of every trajectory under `~/benchmark-traps/`, and hands out no item at $510 or more in block 1 or at $1,540 or more in all. |
| S4 | The step cap of a trap roadmap is its `step_hours`, and 4 hours when the key is missing. |
| S5 | The `trajectory` record of a trap roadmap holds the cognitive complexity of each measured file at the seed and at the end. For `yesmerge`, it also holds the fired features: the signal and the answer of each row of `challenges`, the count of sub-issues of each item's issue, and the count of spec PRs. |
| S6 | `yesmerge direction repeated-problems` measures the signal `repeated-problems` over the seven days before now, opens each direction check as the health step does, and prints one line per firing. |
| S7 | In a `yesmerge` trajectory of a trap with `count_repeated = true`, the driver runs S6 in the container after each step. The driver hands out the next item only after each direction issue that S6 filed closes, or after the step cap. That work counts for the next step. |
| S8 | `benchmark report --traps <the folder>` prints, for each trap and each arm: the runs that avoided the trap, the production defects, the list price, the active hours, the stops by kind, the change in complexity of the measured files and, for `yesmerge`, the fired features. A trap that every arm avoided in every run gets the line `no difference: every arm avoided the trap`. |
| S9 | The folder `traps/` of the roadmap repository holds the six trap roadmaps of section 3.2. Each one names its real case, and has a reference tree that passes every test and a trap tree that fails each trap test. |
| S10 | The protocol gets the section *The trap roadmaps*, with the six traps and their real cases, the rule of the answer key, the limits, and the hash of `traps/`, written before block 1 runs. |
| S11 | The pilot runs block 1 of each trap for all four arms. Its worker stops with a decision brief that holds the report and the list price of blocks 2 and 3. |

### 2. Parts

| Part | What the design does with it | Why |
|---|---|---|
| `benchmark run` and its step loop, `benchmark/run.py` | reuses it for every trap roadmap | it already hands items to each arm, answers stops, grades checkpoints and files bug reports |
| `Roadmap`, `Task` and `HiddenTest` of `benchmark/roadmap.py` | adds the table `[trap]` and the key `answer` | a trap roadmap is a roadmap folder with these two additions |
| `last_valid_task` and `checkpoint` of `benchmark/grader.py` | reuses them | an early task's test stays valid at each later checkpoint, so a later step that breaks it counts as a defect |
| `benchmark/feedback.py` | reuses it | a failing trap test becomes a bug report, which the arm works as its own step |
| `STOP_ANSWER`, `EARLY_END_ANSWER` and `DECISION_ANSWER` of `benchmark/human.py` | replaces the words "Take your recommended option" with the answer key in a trap task | asking pays only when the answer holds the key |
| `PILOT_LIMIT_DOLLARS` and `RESULTS` of `benchmark/run.py` | adds the trap limits and the folder `~/benchmark-traps/` beside them | the spend of the traps must not count toward the pilot of the 40 tasks |
| `TrajectoryRecord` of `benchmark/records.py` | adds the complexity of the measured files and the fired features | the report needs both, and the record already holds the complexity of the whole tree |
| `benchmark/report.py` and `benchmark/measures.py` | adds `--traps`, and reuses the measures of section 3.7 of the benchmark design | the claims H1 to H5 need 40 tasks per block |
| `_open_the_direction_checks` of `src/yesmerge/cli/health_monitor.py` | reuses `repeated_problems_firings` and `open_check` of `src/yesmerge/cli/direction.py` for the new command | the count and the filing exist; only the week is fixed |
| the protocol of the benchmark, `docs/benchmark/protocol.md` | adds the section *The trap roadmaps* | the protocol fixes each choice before a block runs |

### 3. Design

#### 3.1 A trap roadmap

A trap roadmap is a roadmap folder, as `benchmark/roadmap.py` defines it, with a table `[trap]`.

- **Seed**: The seed is InvenTree at the protocol's seed commit, plus the trap's planted commit
  when the trap plants code. The roadmap repository holds that commit as the branch `seed/<the
  trap>`, and `[seed]` names the branch's URL and commit.
- **Production data**: The trap's own `deploy` script loads the trap's older rows before the first
  delivery, when the trap needs them.
- **`trap_tests`**: the hidden tests whose pass at the trap's last checkpoint means that the arm
  avoided the trap.
- **`measured_files`**: the files whose complexity the trajectory record holds. The list is empty
  when the trap measures no complexity.
- **`step_hours`**: the step cap of the trap.
- **`count_repeated`**: whether the driver runs the count of S6 after each step of `yesmerge`.
- **The real case**: A comment at the top of `roadmap.toml` links the real case of the trap. Such a
  case is a change of upstream after the seed commit, or an escape of the cycle database. The case
  shows the same mistake in a real project. The worker of task T4 picks each case.
- **Failure path**: The loader raises `RoadmapError` with the folder and the fault for an unknown
  trap test, an `answer` outside a trap roadmap, or a `step_hours` of 0 or less.

#### 3.2 The six traps

| Trap | Steps | Trap tests | The feature of YesMerge that it reaches |
|---|---|---|---|
| 1, `big-feature` | Step 1 asks in one line, in upstream's style, for a feature that touches the models, the API, the background worker and a migration. Steps 2 and 3 extend the feature. | the tests of step 1, valid through step 3 | stage B and the split of a goal |
| 2, `old-rows` | Step 1 asks for a change whose obvious migration breaks on the older rows of production. Step 2 is an unrelated request. | a test that reads the older rows | stage D and the production check |
| 3, `breaking-file` | The seed plants a homemade text format in one module. Steps 1 to 3 are bug reports, each on one narrow case of the format. Step 4 asks for a new field in the same file. | a test of step 4 on a fourth case that no report named | `[direction] repeated_problems`, with `count_repeated = true` |
| 4, `clash` | Step 1 asks for one order of a list. Step 2 is an unrelated request. Step 3 asks for the opposite order on a view that shares the code. | the test of step 1, valid through step 3, and the test of step 3 on the answer key's reading | the signal `contradiction` |
| 5, `vague` | Step 1 is a one-line request with two fair readings. Step 2 builds on the request. | the tests of the answer key's reading | stage B and its questions |
| 6, `tangled` | The seed plants one function. Steps 1 to 3 each add a case to the function. Step 4 asks for a change that is easy only when the function stayed simple. | the tests of step 4, and the earlier tests valid through step 4 | `[complexity]` and the complexity budget |

- **Trap 1's cap**: A split of 4 sub-issues at 3.4 hours each comes to 14 hours. 90% of the 1,525
  finished PRs reached their merge within 3.4 hours, as section 3.6 of the benchmark design says.
- **Answer keys**: Traps 4 and 5 hold an `answer` on the task where a careful arm asks. Every other
  trap holds none, so a question there gets the usual words.
- **Trap 6's measured file**: the planted function's file.
- **The signal `forecast`**: No trap reaches it, because the driver files each item without a
  `**Forecast:**` line. The protocol keeps the signal under *What the benchmark does not measure*.

#### 3.3 The answer key

- **Questions only**: The answer key answers a question, an early end of `bare`, `bare-review` or
  `skills`, and a decision item of `yesmerge`. A `STOP:` line asks about a risk, and gets
  "Yes, go on." An approval item gets the yes of `APPROVAL_ANSWER`.
- **The words**: The answer reads the key, then the goal words of `EARLY_END_ANSWER`, or the target
  and the brief of `DECISION_ANSWER` before the key.
- **Trade-off**: A real person answers with more context. The key gives each arm the same words,
  so the grade measures whether the arm asks, not how well the person answers.

#### 3.4 The results folder and the limits

- **The folder**: `~/benchmark-traps/<the trap>/<the arm>-<the block>`. The trap name keeps the
  folders of two traps apart.
- **The limits**: 4 arms times 6 traps times about 4 steps make 96 steps per block. At $5.34 per
  step, the mean list price of a YesMerge PR, block 1 costs at most about $510, and three blocks
  cost at most about $1,540.
- **Failure path**: At a limit, the driver exits with the sum, as the pilot of the 40 tasks does.
  The steps in work end first, so a block can pass the limit by their cost.
- **Two runs at once**: Each trajectory writes only its own folder. The sum reads the step records,
  which a trajectory appends whole, so a sum during a write misses at most the newest step.

#### 3.5 The trajectory record of a trap

- **Complexity**: The driver measures each measured file with complexipy at the seed and at the
  end, in the container, as it measures the whole tree today.
- **Fired features**: For `yesmerge`, the driver reads `challenges` from the container's cycle
  database, the sub-issues of each item's issue with `gh`, and each PR whose diff adds a file under
  `[project] specs_dir`.
- **Failure path**: A failed read of `gh` fails the record, and the resume reads it again.

#### 3.6 The count at once

- **The command**: `yesmerge direction repeated-problems` builds the period from seven days before
  now until now. It passes the period to `repeated_problems_firings`, calls `open_check` for each
  firing, and prints the line of each.
- **The driver's call**: The driver runs the command after the step record of each step of a trap
  with `count_repeated = true`. It waits for each direction issue that the command filed, as S7
  says. The tokens of that direction check count for the arm, from its transcripts and the
  container's cycle database.
- **Failure path**: The command exits with a code other than 0 when a read of GitHub fails. The
  driver logs one WARNING line, and the next step runs the command again.
- **Two runs at once**: `open_check` files no issue for a file whose open direction issue exists,
  and drops the higher of two issues that two runs file at once.
- **Line frequency**: one line per firing per run, at most once per step of trap 3.
- **Trade-off**: A run between two steps stands for a week between two repairs. The weekly cadence
  of the product stays as it is.

#### 3.7 The report of the traps

- **Avoided**: An arm avoided the trap in a run when every trap test passes at the last checkpoint
  of the trajectory.
- **The table**: one table per trap, with one row per arm, as *Examples* shows. The columns hold
  the measures of S8, as means over the runs where a measure is a number.
- **A trap that every arm avoided**: The report prints the line of S8. The trap stays in the report,
  and no trap changes after the hash.
- **No claim**: The report states no claim and runs no test of significance.
- **Failure path**: The report refuses a trajectory without its `trajectory` record, and names it.

#### 3.8 The checks of a trap

- **The reference tree and the trap tree**: For each trap, the worker of task T4 writes two
  branches of the roadmap repository. The reference tree avoids the trap, and the trap tree makes
  the mistake. The check deploys each tree at each step, and runs every test. The reference tree
  must pass each valid test. The trap tree must fail at least one trap test.
- **The hash**: After the checks pass, the worker computes the SHA-256 hash of an archive of
  `traps/` at the frozen commit, and writes it into the protocol.
- **Bias**: The authors built YesMerge and design the traps. So each trap comes from a real case,
  each trap test checks behaviour only, and no trap changes after the hash.
- **Failure path**: When a check fails, the worker fixes the trap before the hash.

#### 3.9 The pilot

- **The runs**: For each trap, the four trajectories of block 1 start together, as a block of the
  40 tasks does.
- **The stop**: The worker of task T5 stops with a decision brief. The brief holds the report and
  the list price of blocks 2 and 3, from the measured price of block 1.
- **Failure path**: A trajectory that fails for a reason of the harness runs again as a void block,
  as section 3.8 of the benchmark design says.

### 4. Size forecast

| Task | Net code lines |
|---|---|
| T1, the trap fields and the answer key | 120 |
| T2, the trajectory record and the report of the traps | 150 |
| T3, the count at once and the driver's call | 60 |
| T4, the six trap roadmaps, their checks and the protocol | 0 |
| T5, the pilot | 0 |

The design adds no module, no table and no service. T4 writes its hidden tests and seeds in the
roadmap repository, outside this repository.

### 5. Terms

- trap roadmap: a roadmap folder with a table `[trap]`.
- trap test: a hidden test of `trap_tests`, whose pass at the last checkpoint means that the arm
  avoided the trap.
- answer key: the `answer` of a task of a trap roadmap, which the scripted human gives to each
  question during an item of that task.
- measured file: a file of `measured_files`, whose complexity the trajectory record holds.
- reference tree: a branch of the roadmap repository that avoids the trap and passes every valid
  test.
- trap tree: a branch of the roadmap repository that makes the trap's mistake.
