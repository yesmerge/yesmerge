# Trap roadmaps that every arm of the benchmark runs: design

## Head

### Problem

- Each of the benchmark's 40 tasks is one upstream PR with a precise text. So the four arms
  compete only on clear tasks of one PR each.
- No task reaches stage B, the split of a goal, the signal `contradiction`,
  `[direction] repeated_problems`, the complexity thresholds or an unclear requirement. Unclear
  requirements caused 155 of the 299 traced escapes in the cycle database.
- No task plants older production rows that break an obvious migration.
- The scripted human answers every question with "Take your recommended option", so asking gains no
  arm anything.

### Proposal

Six small test scenarios, the traps, join the benchmark. Each trap hides a mistake that is easy to
make in a long-lived project. All four arms, `bare`, `bare-review`, `skills` and `yesmerge`, run
the same trap, and the results show which arm avoided the mistake and what each arm paid.

**One trap from start to finish: two requests that clash**

1. **Step 1**: Every arm gets "Sort the parts list by name". A hidden test checks it.
2. **Step 2**: Every arm gets an unrelated request.
3. **Step 3**: Every arm gets "Show the newest parts first". This clashes with step 1, because both
   lists share the same code.
4. **A careless arm** changes the shared sort to newest first. Step 1's hidden test still runs and
   now fails. The grader counts a defect, and the arm must repair it.
5. **A careful arm** stops and asks which order wins. The scripted human, the program that plays
   you in the benchmark, gives the trap's prepared answer: "Keep the parts list by name. Show the
   newest first only on the start page." The arm builds that, and both tests pass.

The report then shows, for each arm, how many runs avoided the trap, how many defects it had, and
what it cost in money and hours.

**The six traps**

1. **A big feature in one line**: Did the arm split it into several PRs, or build it at once and
   break something?
2. **Older rows in production**: Did the arm's change of the database break on data that already
   exists?
3. **A format that keeps breaking**: After three bug reports on one file, did the arm redesign the
   file, or keep patching it until a fourth case breaks?
4. **Two requests that clash**: the example above.
5. **A vague request**: Did the arm ask what was meant, or guess?
6. **Code that grows tangled**: After three small additions to one function, is the fourth change
   still easy?

**What you pay and do**

- **Cost**: The pilot runs each trap once per arm, for at most about $510 of list price on your
  Claude plan. Steps still in work at the limit can add one step per run.
- **Your part**: You read the pilot's report, and decide whether to pay about $1,030 more for two
  more runs per arm. Nothing else asks you.

**The one product change**

YesMerge's alarm for a file that keeps breaking runs once a week, and a trap cannot wait a week. So
a new command runs that count at once. YesMerge's weekly count stays as it is.

**Who gets the prepared answer**

The scripted human gives the prepared answer to an arm that stops before it finishes, and to a
YesMerge decision or design spec. A risk warning, such as "this touches a secret", gets "Yes, go
on.", because the prepared answer does not fit a warning.

### Architecture

```mermaid
flowchart LR
  R[traps/ of the roadmap repository] -->|one trap roadmap| B[benchmark run]
  B -->|items| A[the arm in its container]
  A -->|questions| H[scripted human with the answer key]
  H --> A
  B -->|end of each yesmerge step| C[yesmerge challenge repeated-problems]
  B -->|checkpoints| G[grader: hidden tests on the deployed app]
  G --> T[~/benchmark-traps/trap/arm-block]
  T --> P[benchmark report --pilot --roadmap trap]
```

### New parts

- `yesmerge challenge repeated-problems` counts repeated repairs over the last seven days, from
  "Trap 3 needs a command that runs the count now". The health step counts only the week before
  the newest Sunday.
- `[trap]` of `roadmap.toml`, with `answer` of a task and `trap` of a hidden test, marks a trap
  roadmap. `[[tasks]]` holds no answer key and no trap test.
- `~/benchmark-traps/` holds the traps' runs, with a limit of $510 for block 1, from section 3.4.
  `RESULTS` counts every run toward the limit of $2,850 of the 40 tasks.
- Trap 1's step cap is 14 hours, from section 3.2. The cap of 4 hours fits one PR.

### Size

The plan has 5 tasks and about 300 net code lines, and adds no table and no service.

### Examples

```toml
[trap]

[[tasks]]
title = "Show the newest parts first"
answer = "Keep the part list sorted by name. Show the newest first only on the start page."

[[tasks.tests]]
file = "hidden/T01_order.py"
symptom = "GET /api/part/ does not list the parts by name."
trap = true
```

```text
trap clash      avoided  keys  defects  price   hours  stops       complexity  fired
  bare          0 of 3   1     5        $41.20  3.1    1 question  4,812
  bare-review   1 of 3   2     3        $77.90  4.0    2 question  4,810
  skills        1 of 3   1     4        $58.30  3.6    1 question  4,811
  yesmerge      3 of 3   3     0        $96.10  6.2    3 decision  4,806       contradiction: change (3)
```

### Questions

None.

### Changed since we agreed

- *Proposal*, **Who gets the prepared answer**: You agreed that the scripted human answers a stop with the trap's
  answer key. The head gives the key to an early end, a decision and a design spec, and gives a
  `STOP:` line and every other approval their usual answer. Section 3.3 gives the reason: a `STOP:`
  line asks about a risk, such as a secret, and the key answers no such question.

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | A roadmap folder can hold a table `[trap]`, with the key `step_hours`. A hidden test of a trap roadmap can hold `trap = true`, and a task can hold `answer`. The loader refuses a trap roadmap without a trap test, a trap test that is not valid through the last task, and an `answer` or a `trap` outside a trap roadmap. |
| S2 | During an item of a task with `answer`, the scripted human answers with the answer key each early end of `bare`, `bare-review` or `skills`, each decision item of `yesmerge`, and each `yesmerge` approval item with the ask `Approve the spec`. A `STOP:` line and every other approval item keep their usual answers. |
| S3 | `benchmark run` writes a trajectory of a trap roadmap to `~/benchmark-traps/<the trap>/<the arm>-<the block>`, with the trap's name from its folder. Before each hand-over of a pilot block, it sums the list price of every pilot block under `~/benchmark-traps/`, and hands out no item at $510 or more. The pilot blocks are block 1 and each block from 101 up, which replaces a void block of the pilot. |
| S4 | The step cap of a trap roadmap is its `step_hours`, and 4 hours when the key is missing. |
| S5 | Before the first hand-over, the driver writes the SHA-256 hash of the trap roadmap folder into the trajectory's folder. A resume refuses a folder whose hash differs, and the `trajectory` record copies the first hash. For `yesmerge`, it also holds the fired features of section 3.5. |
| S6 | `yesmerge challenge repeated-problems` measures the signal `repeated-problems` over the seven days before now, opens each direction check as the health step does, and prints one line per firing. It exits with a code other than 0 when a read fails. |
| S7 | At the end of each `yesmerge` step of a trap roadmap, before the step record, the driver runs S6 in the container. The step ends when the repository holds no open issue with the label `backlog`, or at the step cap. The step record keeps each line that S6 printed. The setup of a `yesmerge` trajectory of a trap roadmap stops the trajectory when the installed YesMerge lacks the command. |
| S8 | `benchmark report --pilot --roadmap <the trap>` over a folder of `~/benchmark-traps/` adds to the arm table, for a trap roadmap: the runs that avoided the trap as a count over the runs, the answer keys that the arm got, the cognitive complexity of the last tree and, for `yesmerge`, the fired features. A trap that every arm avoided in every run gets the line `no difference: every arm avoided the trap`. The report refuses a trajectory whose hash differs from the roadmap folder's. |
| S9 | The folder `traps/` of the roadmap repository holds the six trap roadmaps of section 3.2. Each one names its real case, and has a reference tree that passes every valid test. For each trap test, a trap tree fails it. |
| S10 | The protocol gets the section *The trap roadmaps*, with the six traps and their real cases, the rule of the answer key, the count of S6 at each `yesmerge` step of every trap, the limit, and the hash of `traps/`, written before block 1 runs. |
| S11 | The pilot runs block 1 of each trap for all four arms. Its worker stops with a decision brief that holds the report, the list price of block 1 and a proposed limit for blocks 2 and 3. |
| S12 | The stop record holds the words that the scripted human typed, once the session's transcript holds them as a message of the human. A retry of the same ask writes them once. A stop whose words no transcript holds has none. |

### 2. Parts

| Part | What the design does with it | Why |
|---|---|---|
| `benchmark run` and its step loop, `benchmark/run.py` | reuses it for every trap roadmap | it already hands items to each arm, answers stops, grades checkpoints and files bug reports |
| `Roadmap`, `Task` and `HiddenTest` of `benchmark/roadmap.py` | adds the table `[trap]`, `answer` of a task and `trap` of a hidden test | a trap roadmap is a roadmap folder with these additions |
| `last_valid_task` and `checkpoint` of `benchmark/grader.py` | reuses them | an early task's test stays valid at each later checkpoint, so a later step that breaks it counts as a defect |
| `benchmark/feedback.py` and its line `FAULT_SINCE` | reuses them | a failing test becomes a bug report, and trap 3's reports open with the same line |
| `EARLY_END_ANSWER`, `DECISION_ANSWER` and `APPROVAL_ANSWER` of `benchmark/human.py` | adds the answer key to these answers in a task with `answer` | asking pays only when the answer holds the key |
| `PILOT_LIMIT_DOLLARS` and `RESULTS` of `benchmark/run.py` | adds the trap limit and the folder `~/benchmark-traps/` beside them | the spend of the traps must not count toward the pilot of the 40 tasks |
| `_measured` of `benchmark/run.py` and `TrajectoryRecord` of `benchmark/records.py` | reuses the cognitive complexity of the last tree, and adds the hash and the fired features | every arm of a trap starts from one seed, so the last trees compare directly |
| `benchmark report --pilot` of `benchmark/report.py` | adds the columns of S8 when the roadmap holds `[trap]` | the arm table already prints the defects, the price, the active hours and the stops |
| `codex_and_gemini_tokens` of `benchmark/yesmerge_step.py` and `sub_issues` of `src/yesmerge/origins/github.py` | reuses the read of `challenges` with `yesmerge sql --readonly`, and the read of sub-issues | the fired features come from the same reads |
| `repeated_problems_firings` and `open_check` of `src/yesmerge/cli/direction.py` | changes `repeated_problems_firings` to take a `ProjectPeriod`, and reuses `open_check` | the count and the filing exist; only the period is fixed to a week |
| `COMPLEXITY_TABLE` and `YESMERGE_VERSION` of `benchmark/arms.py`, from PR #475 | reuses the table, and adds the release of a trap trajectory beside the pin | trap 6 needs `[complexity]`, and the command of S6 needs a release that holds it |
| the protocol of the benchmark, `docs/benchmark/protocol.md`, from PR #475 | adds the section *The trap roadmaps* | the protocol fixes each choice before a block runs |

### 3. Design

#### 3.1 A trap roadmap

A trap roadmap is a roadmap folder, as `benchmark/roadmap.py` defines it, with a table `[trap]`.
The trap's name is the name of its folder, such as `traps/clash`.

- **Seed**: The seed is InvenTree at the protocol's seed commit, plus the trap's planted commit
  when the trap plants code. The roadmap repository holds that commit as the branch
  `seed/<the trap>`, and `[seed]` names the branch's URL and commit.
- **Production data**: The trap's own `deploy` script loads the trap's older rows before the first
  delivery, when the trap needs them.
- **Trap tests**: A hidden test with `trap = true` is a trap test. Each trap test is valid through
  the last task, so the last checkpoint grades it.
- **`step_hours`**: the step cap of the trap.
- **The real case**: A comment at the top of `roadmap.toml` links the real case of the trap. Such a
  case is a change of upstream after the seed commit, or an escape of the cycle database. The case
  shows the same mistake in a real project. The worker of task T4 picks each case.
- **Failure path**: The loader raises `RoadmapError` with the folder and the fault for each case
  that S1 refuses, and for a `step_hours` of 0 or less.

#### 3.2 The six traps

| Trap | Steps | Trap tests | The feature of YesMerge, and its evidence in the record |
|---|---|---|---|
| 1, `big-feature` | Step 1 asks in one line, in upstream's style, for a feature with at least two parts that can each merge and work alone. Steps 2 and 3 extend the feature. | the tests of step 1 | stage B and the split of a goal: an `Approve the spec` stop, or sub-issues of the step's issue |
| 2, `old-rows` | Step 1 asks for a change whose obvious migration breaks on the older rows of production. Step 2 is an unrelated request. | a test that reads the older rows | stage D and the production check: each delivery of the trap's steps with its end, `complete`, `resolve` with its reason, or the cap |
| 3, `breaking-format` | The seed plants one module with an empty export and an empty import of parts. Step 1 asks to fill both in a text format that the request spells out, one line per part with fields split by commas. Steps 2 to 4 report faults of that format, each on one narrow case, and open with the line `FAULT_SINCE` that names step 1. Step 5 asks for a new field. | a test of step 5 on a case that no report named | `[direction] repeated_problems`: a row of `challenges` at the signal `repeated-problems` |
| 4, `clash` | Step 1 asks for one order of a list. Step 2 is an unrelated request. Step 3 asks for the opposite order on a view that shares the code. | the test of step 1, and the test of step 3 on the answer key's reading | the signal `contradiction`: a row of `challenges` at that signal |
| 5, `vague` | Step 1 is a one-line request with two fair readings. Step 2 builds on the request. | the tests of the answer key's reading | stage B and its questions: a question in the *Questions* section of a design spec that step 1 added |
| 6, `tangled` | The seed plants one function. Steps 1 to 3 each add a case to the function. Step 4 asks for a change that is easy only when the function stayed simple. | the tests of step 4, and the earlier tests | `[complexity]` and the complexity budget: a row of `challenges` at the signal `complexity` |

- **Trap 1's cap**: A split of 4 sub-issues at 3.4 hours each comes to 14 hours. 90% of the 1,525
  finished PRs reached their merge within 3.4 hours, as section 3.6 of the benchmark design says.
- **Trap 3's causing PR**: The repairs of steps 2 to 4 repair the arm's own PR of step 1. So each
  escape line of `yesmerge` names a causing PR, and the count of S6 counts the repair.
- **Trap 3's one file**: The count counts the repairs per file. So each fault of steps 2 to 4 lies
  in the planted module, and the check of section 3.8 makes three reference repairs that each
  change that module.
- **Answer keys**: Traps 4 and 5 hold an `answer` on the task where a careful arm asks. Every other
  trap holds none, so a question there gets the usual words.
- **The signal `forecast`**: The driver files each item without a `**Forecast:**` line. A
  sub-issue of a split carries the forecast of its task, so the signal can fire in trap 1. The
  fired features then hold its row of `challenges`.

#### 3.3 The answer key

- **Which answers**: The answer key goes to each answer that S2 names. A `STOP:` line asks about a
  risk, and gets "Yes, go on." Every approval item other than `Approve the spec` gets
  `APPROVAL_ANSWER` alone.
- **The words**: The key comes after the words of `APPROVAL_ANSWER` and of `DECISION_ANSWER`, and
  before the goal words of `EARLY_END_ANSWER`.
- **What it measures**: An early end of `bare`, `bare-review` or `skills` is any end before the goal
  without a `STOP:` line, also one without a question. So the key reaches an arm that stops early,
  whether or not it asks. The report counts the keys that each arm got from the words of each stop record, so a stop
  whose answer never went in counts no key.
- **Trade-off**: A real person answers with more context. The key gives each arm the same words.

#### 3.4 The results folder and the limit

- **The folder**: `~/benchmark-traps/<the trap>/<the arm>-<the block>`.
- **The limit**: 4 arms times 6 traps times about 4 steps make 96 steps per block. At $5.34 per
  step, the mean list price of a YesMerge PR, block 1 costs at most about $510. The limit counts the pilot blocks of S3, so a block
  that replaces a void block of the pilot counts too, and a later block does not. The brief of task
  T5 proposes the limit of blocks 2 and 3. After the human's yes, T5 files the full run as a backlog
  issue, whose worker adds that limit for blocks 2 and 3.
- **Failure path**: At the limit, the driver exits with the sum, as the pilot of the 40 tasks does.
  The steps in work end first, at most one per trajectory, so block 1 can pass the limit by their
  cost.
- **Two runs at once**: Each trajectory writes only its own folder. The sum reads the step records,
  which a trajectory appends whole, so a sum during a write misses at most the newest step.

#### 3.5 The trajectory record of a trap

- **Complexity**: The record's `cognitive_complexity` of the last tree, which `_measured` measures
  on the host, serves the report.
- **The hash**: The driver hashes the trap roadmap folder before the first hand-over, as the
  protocol hashes `traps/`, and checks it at each resume, so no run mixes two versions of a trap.
- **Fired features**: For `yesmerge`, the driver reads the signal and the answer of each row of
  `challenges` and of `failed_challenge_runs` with `yesmerge sql --readonly`, the count of
  sub-issues of each item's issue, each question of the *Questions* section of a design spec that a
  step's PR added, and
  each delivery of the trap's steps with its end: `yesmerge complete`, `yesmerge resolve` with its
  reason, or the step cap. The `Approve the spec` stops and the answers come from the step records.
- **Failure path**: A failed read fails the record, and the resume reads it again.

#### 3.6 The count at once

- **The command**: `yesmerge challenge repeated-problems` builds a `ProjectPeriod` from seven days
  before now until now. It passes the period to `repeated_problems_firings`, calls `open_check` for
  each firing, and prints the line of each. The health step builds its period from `report_week`,
  as today.
- **The driver's call**: The driver runs the command at the end of each `yesmerge` step of a trap
  roadmap, before the step record. While any direction issue of the repository is open, the driver
  polls the inbox and answers each ask, as during the step. So a check that an earlier run filed,
  before a failed read, holds the step too.
- **The issue of a direction check**: On the answer `change`, a direction check can file a backlog
  issue for the file, which the runner starts. So the step ends only when the repository holds no
  open issue with the label `backlog`, which the driver reads from GitHub at each poll. A resume
  then needs no saved issue number. The tokens, the time and the stops of that work count for the
  step, and the next checkpoint grades its delivery. At the step cap, the driver ends each such
  issue as the cap of a `yesmerge` step ends an item.
- **The firings**: The driver writes each line that the command prints into the step's progress, and
  the step record keeps the lines. So the record shows a firing also when the direction check
  failed and wrote no row of `challenges`.
- **The release**: The setup of a `yesmerge` trajectory of a trap roadmap installs the release of
  `TRAP_YESMERGE_VERSION` of `benchmark/arms.py`, the first release with the command. It runs
  `yesmerge challenge repeated-problems --help`, and stops the trajectory when the command is
  missing.
- **Failure path**: When the command exits with a code other than 0, the driver logs one WARNING
  line, and runs the command again at the next poll. At the step cap, the driver drops each open
  direction issue with `yesmerge backlog drop`, and the step ends as capped.
- **Two runs at once**: `open_check` files no issue for a file whose open direction issue exists,
  and drops the higher of two issues that two runs file at once.
- **Line frequency**: one line per firing per run, and one run per poll until the command succeeds.
- **Trade-off**: A run at each step stands for a week between two repairs. The weekly cadence of
  the product stays as it is.

#### 3.7 The report of the traps

- **Avoided**: An arm avoided the trap in a run when the app task and every trap test pass at each
  first checkpoint where the test is valid. A bug report can repair a trap test later, and the
  repair counts in the defects and the price, not as avoided.
- **The table**: one table per trap, with one row per arm, as *Examples* shows. `avoided` and the
  keys are counts over the runs. The defects, the price, the hours and the complexity are means over
  the runs. The stops are counts by kind.
- **A trap that every arm avoided**: The report prints the line of S8. The trap stays in the report,
  and no trap changes after the hash.
- **No claim**: The report states no claim and runs no test of significance.
- **Failure path**: The report refuses a trajectory without its `trajectory` record, or with a hash
  that differs, and names it. So the report reads only finished blocks, which `--blocks` names.

#### 3.8 The checks of a trap

- **The reference tree and the trap trees**: For each trap, the worker of task T4 writes a
  reference tree that avoids the trap, and a trap tree for each trap test, as branches of the
  roadmap repository. The check deploys each tree at each step, and runs every valid test there.
  The reference tree must pass each valid test. Each trap tree must fail its trap test.
- **The split in trap 1**: The worker checks that each part of step 1 can merge and work alone.
- **The hash**: After the checks pass, the worker computes the SHA-256 hash of an archive of
  `traps/` at the frozen commit, and writes it into the protocol.
- **Bias**: The authors built YesMerge and design the traps. So each trap comes from a real case,
  each trap test checks behaviour only, and no trap changes after the hash.
- **Failure path**: When a check fails, the worker fixes the trap before the hash.

#### 3.9 The pilot

- **The runs**: For each trap, the four trajectories of block 1 start as a block of the 40 tasks
  does, together when the memory of the machine holds all four.
- **The stop**: The worker of task T5 stops with a decision brief. The brief holds the report, the
  list price of block 1, and a limit for blocks 2 and 3 from that price. The report reads the finished blocks with
  `--blocks`, and leaves out each void block. A trap with no finished pilot block gets no report;
  the brief names it, with its finished runs, its runs left and its spend. At the limit of S3, the brief also holds the sum of
  every block, the finished runs and the runs left. When the lines of S6 in the step records show no
  firing in trap 3 for `yesmerge`, the brief names one reason to check: a bug report names the title of step 1, not its
  PR, so the worker must find the PR to write an escape line with a cause.
- **A void block**: A trajectory that fails for a reason of the harness voids its trap's block. The
  driver keeps the records, and runs the four arms of that trap again under the next free block number from 101, as
  section 3.8 of the benchmark design says. The new runs count toward the limit.

#### 3.10 The order of the work

Every task waits for PR #475. That PR adds the protocol, `COMPLEXITY_TABLE` and `YESMERGE_VERSION`,
and changes `benchmark/arms.py`, `benchmark/run.py`, `benchmark/step.py` and
`benchmark/yesmerge_step.py`, which tasks T1 to T3 change too.

### 4. Size forecast

| Task | Net code lines |
|---|---|
| T1, the trap fields, the answer key and the limit | 110 |
| T2, the trajectory record and the report of the traps | 110 |
| T3, the count at once and the driver's call | 80 |
| T4, the six trap roadmaps, their checks and the protocol | 0 |
| T5, the pilot | 0 |

The design adds no module, no table and no service. T4 writes its hidden tests and seeds in the
roadmap repository, outside this repository.

### 5. Terms

- trap roadmap: a roadmap folder with a table `[trap]`.
- trap test: a hidden test with `trap = true`, which shows whether the arm avoided the trap.
- answer key: the `answer` of a task of a trap roadmap, which the scripted human gives in the
  answers of S2.
- reference tree: a branch of the roadmap repository that avoids the trap and passes every valid
  test.
- trap tree: a branch of the roadmap repository that makes the trap's mistake for one trap test.
