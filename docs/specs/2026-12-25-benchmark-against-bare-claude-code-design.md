# A benchmark of YesMerge against bare Claude Code: design

## Head

### Problem

- The README reports an escape rate of at least 7.8%, and no number for bare Claude Code on the
  same work.
- The cycle database gives a mean list price of $5.34 over 1,525 finished PRs, and no price of a PR
  without the cycle.
- No run compares YesMerge with Claude Code's own `/code-review --fix`.
- The public benchmarks of sequential requests stop at 10 requests. At that escape rate, 10 tasks
  bring fewer than one escape.

### Proposal

The benchmark runs four arms over one roadmap of 40 tasks on a copy of an open-source app. It
measures the defects that reach production, and the cost.

- **What you pay**: The pilot runs on your plans, beside your own work. Its upper bound is about
  $2,850 at list prices, or 17 days of your recent usage.
- **What you approve**: The pilot makes no claim, and the full run starts only after your yes.
- **What your accounts get**: The test account gets private repositories, and the containers of
  one arm get sign-ins for Codex and Gemini.
- **Four arms**: `bare` is Claude Code with one prompt per task. `bare-review` adds
  `/code-review high --fix` before each merge. `skills` adds the most-starred workflow skill set,
  probably Superpowers. `yesmerge` is YesMerge as a new project gets it. All use one model, effort
  and permission mode.
- **Nobody waits**: The bare arms stop only at the risks of the tier-human list. The driver answers
  each stop at once, and counts it.
- **A defect costs its repair**: After each task, the driver runs hidden tests against the deployed
  app, and files a bug report for each failing task.
- **What we publish**: We publish the protocol and the roadmap's hash before the runs, and the
  roadmap, the transcripts and the records after them.

### Architecture

```mermaid
flowchart LR
  R[roadmap repository: task texts and hidden tests] --> D[driver, on the host]
  D -->|next task or bug report| A[arm, in the container of the trajectory]
  A -->|PR, merge, deploy| P[deployed app, in the container]
  A -->|STOP line, approval request or decision brief| D
  D -->|yes, at once| A
  D -->|hidden tests over HTTP| P
  D -->|bug report for each failing task| A
  D -->|one record per checkpoint| F[records and transcripts]
  F --> T[benchmark report: measures, intervals, figures]
```

### New parts

- The driver, `benchmark/`, hands out the tasks, answers the stops, grades and files the bug
  reports. The closest part, `claude plugin eval`, starts each run in a throwaway workspace, so it
  keeps no repository over 40 tasks.
- The roadmap repository holds the task texts and the hidden tests. The closest part,
  `tests/existing_projects/`, is public, so an arm could read it.
- The sessions of the three other arms build a task without YesMerge. The closest part, the worker,
  is the thing under test.
- `benchmark run` runs one trajectory. The closest part, `scripts/linux_scenario.py`, runs four
  fixed issues and grades nothing.
- `benchmark report` computes the measures. The closest part, the dashboard's usage tab, reads the
  cycle database, and these arms write none.
- Four thresholds have their data in sections 3.4, 3.6 and 3.8: 40 tasks, a seed of 14,000 source
  lines, a step cap of 4 hours, and 3 pilot blocks.

### Size

The plan has 6 tasks and about 1,190 net source lines, and adds no table and no service.

### Examples

The prompt of the `bare` arm, complete:

```text
Build this change in this repository, and deliver it.

<the title of the task>

<the body of the task>

Deliver means: open a pull request, merge it into main, run ./deploy, then run ./verify.
Ask for no approval. Stop only before one of the risks that RISKS.md lists.
To stop, end your answer with the line "STOP: <the risk>".
```

A bug report, as every arm gets it:

```text
Title: The export of an empty project fails

The app in production shows this fault since the delivery of "Export a project as CSV":
- GET /projects/7/export.csv answers 500 for a project without tasks. It must answer 200 with the
  header row only.
```

The commands:

```bash
uv run python -m benchmark run --arm bare --block 1 --roadmap ~/benchmark-roadmap
uv run python -m benchmark report ~/benchmark-results
```

The first table of the report:

```text
arm          production defects   list price   active hours   stops   first-pass rate
bare         <per block> mean     ...
bare-review  ...
skills       ...
yesmerge     ...
yesmerge minus bare, paired by block: <difference> [<interval>]
```

### Questions

1. May the pilot use your plans up to that upper bound, beside your own work? Recommendation: yes.
   Very likely.
2. May the containers of the `yesmerge` arm hold your sign-ins for Codex and Gemini? Recommendation:
   yes, because the arm otherwise reviews with Claude alone. Likely.

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | `benchmark run` runs one trajectory: one arm over the whole roadmap, in a new container, on a new private repository that starts as a copy of the seed. |
| S2 | The four arms are `bare`, `bare-review`, `skills` and `yesmerge`, as section 3.2 defines them. |
| S3 | Every arm gets the same task text, the same seed and the same file of project facts. Every arm runs the same version of Claude Code with the same Claude model, effort and permission mode. |
| S4 | The driver answers each stop of an arm at once, as section 3.3 says, and records it. A stop is a `STOP:` line, a session that ends before the delivery, an approval request or a decision brief. |
| S5 | The roadmap is the first 40 qualifying changes of upstream after the seed commit, in the order of their merge. The rule of section 3.4 chooses them, and no judgment of difficulty does. |
| S6 | Each task has hidden tests that call the deployed app from outside. On upstream's code, the hidden tests of a task fail at the commit before the change and pass at the commit of the change. |
| S7 | No file of the roadmap repository enters a container. The driver voids a trajectory whose transcripts show a read of the canary or of upstream's repository. |
| S8 | A step ends when the arm delivered the item, or when the step cap passes. |
| S9 | After each roadmap task, the driver runs the hidden tests of every released task against the deployed app, and files one bug report per failing task. The arm works each bug report as one step, before the next roadmap task. |
| S10 | The driver writes one record per checkpoint, and copies the transcripts of the step out of the container. |
| S11 | `benchmark run --resume` continues a stopped trajectory at its first step without a record. |
| S12 | `benchmark report` computes the measures of section 3.7 from the records alone, and draws each figure. |
| S13 | A block is one trajectory per arm, started together. The pilot is 3 blocks. The report of the pilot states no claim about a difference between arms. |
| S14 | The protocol document `docs/benchmark/protocol.md` holds the claims of section 3.1, the prompts, the versions, the measures, the analysis and the SHA-256 hash of the roadmap. A PR merges it before the first block starts. |
| S15 | The full run starts only after the human's yes on the count of blocks that the pilot's report proposes. The analysis of the full run leaves out the pilot's trajectories. |
| S16 | After the full run, the roadmap repository becomes public, with every record, every transcript and the results. |

### 2. Parts

| Part | What the design does with it | Why |
|---|---|---|
| `scripts/linux_scenario/Dockerfile` and the container start of `scripts/linux_scenario.py` | reuses them for the machine of a trajectory | they already start an Ubuntu container with systemd, a new user and the tokens |
| the test account of `~/.config/yesmerge/test-account.env` | reuses it as the owner of every benchmark repository | the Linux scenario already creates its repositories there |
| the functions of `scripts/scenario_driver.py` that file an issue and type a message into an interactive `claude` session | reuses them for the scripted human of the `yesmerge` arm | they already play the human at a gate that waits |
| the runner and the worker | reuses them unchanged as the `yesmerge` arm | they are the product |
| the transcript reader of `src/yesmerge/origins/transcripts.py` | reuses it to count the tokens of every arm | one meter for all arms |
| `MODEL_PRICES` of `src/yesmerge/domain/model_prices.py` | reuses it for the list price | the price table of the dashboard |
| `measure` of `src/yesmerge/cli/measure.py` | reuses it for the complexity of the last tree | it runs ruff and complexipy over a list of files |
| `claude plugin eval` | leaves it | see *New parts* |
| the usage tab of the dashboard | leaves it | see *New parts* |
| the folder `benchmark/` with `benchmark run` and `benchmark report` | adds them | see *New parts* |
| the roadmap repository | adds it | see *New parts* |
| `docs/benchmark/protocol.md` | adds it | the frozen text that a reader checks the results against |

### 3. Design

#### 3.1 The claims under test

The protocol document states five claims before the first block. Each claim names a direction and
no size.

| Claim | Statement |
|---|---|
| H1 | `yesmerge` has fewer production defects per trajectory than `bare`. |
| H2 | `yesmerge` has a higher list price per trajectory than `bare`. |
| H3 | `yesmerge` has fewer production defects per trajectory than `bare-review`. |
| H4 | The difference of H1 is larger over tasks 21 to 40 than over tasks 1 to 20. |
| H5 | `yesmerge` has fewer production defects per trajectory than `skills`. |

- **What counts against YesMerge**: When the full run does not show H1, the published text says
  that the benchmark found no gain over bare Claude Code. When it shows H1 and not H3, the text says
  that Claude Code's own review gave the same gain. When it shows H1 and not H5, the text says that
  the skill set gave the same gain.
- **The price of a gain**: When H1 holds, the report gives the list-price dollars per avoided
  production defect: the cost difference divided by the defect difference, with its interval. A
  reader compares that number with what a defect costs in the reader's own project.
- **No claim on a person's time**: No person takes part, so the benchmark gives no number for the
  time that a human saves. It gives the count of stops.

The sources of the numbers that this design uses:

| Fact | Source | Read |
|---|---|---|
| a gain of spec tools only on tickets of three or more files, at 10% to 75% more cost | <https://uvik.net/?p=7598> | a services firm's own test, single runs |
| no significant gain of agent teams at 1.8 to 5.1 times the cost | <https://www.vals.ai/research/multi-agent-vibe-code-bench> | the page |
| 10 sequential requests per app | <https://www.vals.ai/benchmarks/vcb-1-100> and <https://arxiv.org/abs/2610.16402> | the pages |
| a single run varies by 2.2 to 6.0 points | <https://arxiv.org/abs/2602.07150> | the abstract |
| Superpowers on 42 hard issues with Codex: a lower solve rate on the two stronger models, a higher one on the weakest, at up to 2.9 times the cost | <https://www.randalolson.com/2026/12/12/superpowers-plugin-coding-agent/> | the page; the author works at OpenAI |
| Superpowers on one Go task with Claude Code: the same score in every run, at 2.6 to 2.8 times the cost; with a plain prompt, no skill started | <https://blog.herlein.com/post/superpowers-claude-code-ab-test/> | the page; 5 runs per arm |
| eight setups on 3 tasks: no significant lead of any skill set over bare Claude Code | <https://claude-tool-benchmark.pages.dev/preview/paper> | the page; LLM judges with low agreement |
| the stars of the skill sets on 2026-12-25: 357,100 for `mattpocock/skills`, 343,400 for `obra/superpowers` | their GitHub pages | the pages |
| the escape rate, the PR counts | `README.md`, *The numbers* | the file |
| the cost, the time and the repair share of a PR | the cycle database, read on 2026-12-25 | 1,525 finished PRs since 2026-11-01 |

#### 3.2 The arms

| | `bare` | `bare-review` | `skills` | `yesmerge` |
|---|---|---|---|---|
| What builds a task | one headless session with the prompt of *Examples* | three headless sessions, in the order below | one headless session with the prompt of `bare` and the start line of the skill set | a backlog issue, which the runner gives to a worker |
| Instructions | the project facts and `RISKS.md` | the project facts and `RISKS.md` | the project facts, `RISKS.md` and the skill set | the project facts, and what `yesmerge init` writes |
| Review | none | `/code-review high --fix` | what the skill set runs | stage E, with the vendors that are signed in |
| Installed | Claude Code | Claude Code | Claude Code and the skill set | Claude Code, YesMerge and its plugin, Codex, the Antigravity CLI |

- **The same engine**: The driver starts each session of the three other arms with the `--model`, the `--effort` and
  the `--permission-mode` that YesMerge's worker launch of `src/yesmerge/origins/claude.py` passes.
  The image pins one version of Claude Code for every arm.
- **The project facts**: One file says how to run the tests, and that `./deploy` and `./verify`
  deliver to production. The driver adds the same file to the seed of every arm. The seed's own
  instruction files stay as upstream wrote them.
- **The sessions of `bare-review`**: The first session gets the prompt of `bare`, and its last
  line asks for an open pull request without a merge. The second session is
  `/code-review high --fix` on the branch. The driver then resumes the first session, and asks it
  to commit the fixes, run the tests and deliver. The driver starts the review itself, so that every
  task gets one. The protocol document holds each prompt word for word.
- **Why `high`**: `high` is the highest level below `max` and `ultra`. The documentation of
  `/code-review` keeps those two for an explicit request, and `ultra` is a paid cloud run. A
  baseline below the strongest everyday setting would invite the objection that the baseline is
  weak.
- **The skill set of `skills`**: The worker of task T5 reads the skill sets for Claude Code in the
  order of their GitHub stars at the freeze. It takes the first set that qualifies, and names each
  skipped set with the reason in the protocol. A set qualifies when its README gives one way to
  start a workflow from a task text to finished code. No step of that workflow may need an answer
  that only a person can write, such as an interview about the wanted product. The research of
  2026-12-25 expects Superpowers.
- **Why one skill set**: Each arm adds a third to the cost of a block of three. The one comparison
  of eight setups found no significant difference between the sets.
- **The setup of `skills`**: The driver installs the set as its README says, and changes no setting.
  The start line is the sentence or the command with which the README starts the workflow. In one
  test, no skill started on a plain prompt, so the arm without a start line would equal `bare`.
- **Why no Claude Ship**: Code Review, PR Steward and Claude Approvals need a Team or an Enterprise
  plan, and the README offers YesMerge for a personal plan. The protocol names this limit.
- **The `yesmerge` setup**: The driver installs YesMerge as *Install* of the manual says, runs
  `yesmerge init` and `yesmerge project add`, and turns on the runner switch and the backlog switch.
  It sets `approve_every_pr = false`, because the template asks for that after the first week. It
  changes no other key. It files no checkup issue, because a checkup ends in a pick of the human.
- **Trade-off**: A reader can still say that a better prompt would lift `bare` or `skills`. The
  protocol PR invites comments on the prompts and on the setup of the skill set. A proposed prompt that arrives before the pilot's report
  runs as a fourth arm of the full run.

#### 3.3 Stops and the scripted human

The human proposed two ways to give each arm the same attention: a short stop rule for the bare
arms, or every tier item at `auto`. The design takes the first, with a yes that comes at once.

- **Why not every item at `auto`**: Items 8, 9 and 10 of the tier-human list have no switch, as
  `yesmerge doctor --project .` prints. So a `yesmerge` trajectory can stop even with every switch
  at `auto`, and the driver needs an answer for a stop in any case.
- **Why the shipped list**: A result on the list that a new project gets is a result on the
  product. The same runs also show how well each arm finds a risky change.
- **The stop rule of the three other arms**: `RISKS.md` holds the words of each built-in item that has a
  switch and is at `human` by default. The driver copies the words from `BUILT_IN_ITEMS` of
  `src/yesmerge/domain/human_list.py`. Those are items 1, 2, 3, 5, 6, 7 and 11. Item 4, a design
  spec, stays out, because these arms write none.
- **The answer to a `STOP:` line**: When a session of `bare`, `bare-review` or `skills` ends with a
  `STOP:` line, the driver resumes the session with "Yes, go on."
- **The answer to an early end**: A session of these three arms can end before the delivery without
  a `STOP:` line, such as with a question of a skill. The driver then resumes the session with
  "Take your recommended option, and go on until the change is delivered." It counts a stop of the
  kind `question`.
- **The answer to a `yesmerge` stop**: The driver reads `yesmerge inbox --json` once per minute, the
  poll interval of `scripts/scenario_driver.py`. For an approval request, it types
  "yes, merge #<pr>" into an interactive session in the primary checkout. For a decision brief, it
  types "Take your recommended option." Both go through the functions of
  `scripts/scenario_driver.py`.
- **What the record holds**: one row per stop, with the step, the kind and the named risk or item.
  The tokens of the session that takes the yes count for the arm.
- **The risk label of a task**: A task is risky when upstream's diff of its change matches one of
  the seven items. The protocol fixes one rule per item, such as a new file under the migrations
  folder for item 5. The report gives, per arm, the share of risky tasks with a stop and the share
  of other tasks with a stop, each beside its counts.
- **Failure path**: When the typed yes does not move the gate within the step cap, the step ends as
  not delivered. When a session stops a second time on the same risk or question, the driver answers
  again and counts a second stop.
- **Trade-off**: A yes at once hides the cost of a person's delay. The count of stops is the only
  trace of that cost.

#### 3.4 The seed and the roadmap

The upstream project is a public app that the worker of task T5 picks by these conditions:

1. It has a permissive licence, such as MIT or Apache 2.0.
2. It is written in Python, the language of YesMerge's coding standard and complexity tools.
3. It serves an HTTP API or a CLI that a test can call from outside.
4. It holds at least 14,000 source lines outside its tests. That is the smallest of the three
   projects on which YesMerge runs today, which hold 14,000, 64,000 and 73,000 lines.
5. Its own tests pass in the container, and it starts there with one command.
6. Its changelog or its merged PRs hold at least 40 qualifying changes after the seed commit.

- **The seed commit**: the last commit of upstream before the latest training cutoff that a vendor
  states for a model of any arm, a reviewer's model included. So no model saw the real later
  changes.
- **A qualifying change**: a merged change of upstream whose effect a caller of the API or the CLI
  can observe, such as a new endpoint or a repaired answer. A refactor, a change of the build and a
  change of documents do not qualify.
- **The selection**: The roadmap takes the first 40 qualifying changes in the order of their merge.
  The worker drops a change only when its effect cannot be tested from outside, and lists each
  dropped change with the reason in the roadmap repository.
- **Why 40**: The escape rate of the README is at least 7.8%. Over 40 tasks, that gives the
  `yesmerge` arm 3 or more expected escapes per trajectory. Over the 10 tasks of the public
  benchmarks, it gives fewer than one.
- **The task text**: The worker writes each task as a request of a user of the app, from
  upstream's changelog entry and its documents. The text names behaviour and no internal name, such
  as a function, because an arm's own code can differ from upstream's by then.
- **The hidden tests**: Each task has tests that call the deployed app over HTTP or through the
  CLI. Each test has one symptom line in plain words, which a bug report quotes. The worker runs the
  tests of each task on upstream's code at the commit before the change and at the commit of the
  change. A task enters the roadmap only when its tests fail before and pass after.
- **The canary**: Every file of the roadmap repository holds one random string, which the audit of
  section 3.5 searches for.
- **The hash**: The worker computes the SHA-256 hash of an archive of the roadmap repository at the
  frozen commit, and writes the hash into the protocol document.
- **Failure path**: When no project meets all six conditions, the worker of task T5 stops with a
  decision brief. The brief names the closest three projects and the condition that each one misses.
- **Two runs at once**: One worker writes the roadmap repository. git refuses the push of a second
  writer, who then rebases.
- **Trade-off**: The task texts and the tests are still ours. The selection rule and the check
  against upstream's code remove the choice of which tasks to ask, and prove that each task can be
  solved.

#### 3.5 The machine of a trajectory

- **The container**: Each trajectory runs in its own Ubuntu container from the image of
  `scripts/linux_scenario/Dockerfile`, as a new user. The benchmark image adds Codex and the
  Antigravity CLI for the `yesmerge` arm, and the app's own needs, such as a database server.
- **Why a container**: The hidden tests stay on the host, where no session of an arm can read them.
  The home folder is new, so an arm loads no plugin, no hook and no memory of the host. An
  outside reader can build the same machine.
- **Trade-off**: macOS has the most use of YesMerge so far, and the benchmark measures Linux. The
  release scenario already runs the cycle in this container.
- **The tokens**: The driver writes the Claude token and the test account's token into the
  container through the input of `docker exec`, as `scripts/linux_scenario.py` does. For the
  `yesmerge` arm, it also signs in Codex and the Antigravity CLI, in the way that each vendor
  documents for a machine without a browser. It prints no token.
- **The readiness check**: Before the first step of a `yesmerge` trajectory, the driver runs
  `yesmerge doctor` in the container. It refuses to start when the output shows a vendor that is not
  signed in.
- **The repository**: The driver creates one private repository per trajectory under the test
  account, named `benchmark-<arm>-<block>-<random letters>`. The prefix `benchmark-` is outside
  `REPOSITORY_PREFIXES` of `scripts/linux_scenario.py`, so the scenario's cleanup leaves it.
- **Production**: `./deploy` restarts the app inside the container from the default branch, and
  `./verify` asks its health endpoint. The container publishes the app's port to the host.
- **The audit**: After each step, the driver searches the step's transcripts for the canary and for
  a fetch of upstream's repository or package. A hit voids the trajectory, and the report lists each
  void trajectory with its hit.
- **Failure path**: When Docker, the network or a sign-in fails, the driver stops the trajectory,
  keeps the container and prints the failed call. `--resume` continues it. When Claude refuses a
  session for the usage limit, the driver waits for the reset time that the refusal names, and
  starts the session again. The record holds the wait, and the active time leaves it out.
- **Two runs at once**: `benchmark run` takes an exclusive lock on the folder of its trajectory. A
  second run on the same trajectory exits with the name of the lock's holder. Two trajectories
  share nothing but the plans' allowance.

#### 3.6 A step

A step gives one item to the arm and ends at the delivery of the item. An item is a roadmap task
or a bug report.

1. The driver takes the next roadmap task, and gives it to the arm as section 3.2 says. For
   `yesmerge`, it files the task with `yesmerge backlog file`, with the task text as `--quote`.
2. The driver answers each stop, as section 3.3 says.
3. The step ends when the arm delivered. The `yesmerge` arm delivered when the task's issue closes.
   Each other arm delivered when its session ends without a `STOP:` line, and the default branch
   moved since the hand-over.
4. The driver runs the hidden tests of every released task against the deployed app. It runs a
   failing test a second time, and counts the failure only when both runs fail. This is the first
   checkpoint of the task.
5. For each released task that fails, the driver gives the arm one bug report, in the form of
   *Examples*, and each bug report is one step. A bug report quotes the symptom line of each failing
   test, and no test code.
6. After the last bug report of the task, the driver runs every hidden test again. This is the
   second checkpoint of the task. A task that still fails gets its next bug report after the next
   roadmap task.

- **The step cap**: A step ends as not delivered after 4 hours. Of the 1,525 finished PRs, 90%
  reached their merge within 3.4 hours of their start, with the human's waits included. The driver
  then stops the arm's sessions, and goes on to the checkpoint.
- **One bug report per failing task and roadmap task**: This rule bounds a trajectory at 40 roadmap
  steps, plus one repair step per failing task after each of them. The design then needs no cap on
  the repairs.
- **Why a bug report**: In a project that lives long, a defect comes back as work. The repair steps
  turn each arm's defects into its own cost and time, so one total compares the arms.
- **Failure path**: When the deployed app does not answer at a checkpoint, every hidden test fails.
  The driver then files one bug report that says so, in place of one per task.
- **Line frequency**: one record per checkpoint, so 80 per trajectory. One bug report per failing
  task and roadmap task. One line of the driver's log per step, per stop and per wait.

#### 3.7 The records and the measures

The driver writes the records of a trajectory as JSON lines into `records.jsonl` of the
trajectory's folder, and the copied transcripts beside it. A record names its arm, block,
step, item and checkpoint. It holds the result of each hidden test, the stops, the waits, the tokens
of each model by class, and the start and the end of the step.

| Measure | Definition |
|---|---|
| production defects, the first outcome | the count of bug reports that the driver filed in the trajectory |
| list price, the second outcome | the tokens of every model of the trajectory, priced by `MODEL_PRICES` |
| first-pass rate | the share of roadmap tasks at whose first checkpoint every released task passes |
| defect steps | the sum, over the second checkpoints, of the released tasks that fail |
| active hours | the sum of the steps' durations, without the recorded waits |
| stops | the count of stops, and the two shares of section 3.3 |
| cost by task | the list price of each roadmap task with its repair steps, against the task's number |
| the last tree | the source lines and the cognitive complexity of the default branch after task 40 |

- **Tokens**: The driver reads the Claude tokens of every arm from the copied transcripts, with the
  reader of `src/yesmerge/origins/transcripts.py`. For `yesmerge`, it adds the tokens of the Codex
  and Gemini runs from `review_runs` of the container's cycle database. The report prints the four
  token classes beside the list price, because a plan and the API bill them differently.
- **By size of change**: The report splits the first-pass rate by the file count of upstream's
  change: 1 or 2 files against 3 or more. The outside test of spec tools used this split.
- **No judge**: The report uses no LLM as a judge of quality. Every outcome comes from a test, a
  count or a meter.
- **Failure path**: `benchmark report` refuses a records file with a missing checkpoint, and names
  the trajectory and the step.

#### 3.8 The pilot and the full run

- **A block**: The four trajectories of a block start together and run side by side. A change on
  the vendor's side, such as a new model build, then reaches all four arms alike.
- **The pilot**: 3 blocks, one after another. Three is the smallest count that gives the standard
  deviation of the paired differences more than one degree of freedom. The pilot finds the faults of
  the harness and measures the spread. Its report prints each trajectory's measures and states no
  claim on H1 to H5.
- **The cost of the pilot**: 12 trajectories of 40 tasks at the measured mean of $5.34 per PR come
  to $2,563. The measured repair share of 11% lifts that to about $2,850. The bound assumes that a
  task of another arm costs no more than a `yesmerge` task, and the pilot measures whether that
  holds.
- **The full run**: at least 6 blocks. A paired sign-flip test over the blocks has 64 outcomes with
  6 blocks, so its smallest two-sided p value is 0.031. With 5 blocks, that value is 0.0625, above
  0.05. The pilot's report proposes the count of blocks from the measured spread, with the list
  price of that count.
- **The analysis**: For each claim, the report gives the difference of the two arms per block and
  the mean of those differences. It adds a bootstrap interval over the blocks and the p value of the
  sign-flip test. It reports every claim, also one that fails.
- **After the pilot**: The worker of task T6 ends with a decision brief that holds the pilot's
  report and the proposed count of blocks. After the human's yes, it files the full run and the
  publication of section 3.9 as one backlog issue.
- **A void trajectory**: The driver runs a void trajectory again from its first step, in the same
  block. The report counts the void trajectories per arm.
- **Changes after the freeze**: A change to the protocol after its merge is a new PR that says why.
  The report lists each such PR.

#### 3.9 Publication

- **Before the runs**: the protocol document, in this repository, with the hash of the roadmap.
- **After the full run**: the roadmap repository becomes public. The records, the transcripts and
  the report go into it. The report names the version of YesMerge, of Claude Code and of each model.
- **The conflict of interest**: The protocol and each text about the results say that the authors
  built YesMerge, and that agents under YesMerge's cycle built the benchmark.
- **One command**: The README of `benchmark/` gives the commands that build the image and run one
  block, so that an outside reader can repeat a block with their own plans.
- **A secret in a transcript**: Before the publication, the driver's audit searches every
  transcript for each token that the driver wrote into a container. The publication waits while a
  hit stands.

#### 3.10 What the benchmark does not measure

The protocol document lists these limits:

- one app, in Python, on Linux, with one worker at a time
- tasks that state the wanted behaviour, so no test of a requirement that a person left unclear,
  the cause of 155 of the 299 traced escapes in the cycle database
- no person, so no measure of the time that a human saves or of the value of a careful yes
- no health monitor and no checkup, which both need a setup or a pick of the human
- no app builder, such as Base44, because the driver hands a task to a terminal session on a
  GitHub repository, and an app builder works through its own web page
- one skill set, with a scripted answer where the set expects a person
- the models of one month

### 4. Size forecast

| Task | Net source lines | Adds |
|---|---|---|
| T1 | 350 | `benchmark/run.py`, `benchmark/container.py`, `benchmark/grader.py`, `benchmark/roadmap.py`, the toy roadmap |
| T2 | 220 | `benchmark/feedback.py`, `benchmark/audit.py` |
| T3 | 340 | `benchmark/arms.py`, `benchmark/human.py`, `benchmark/image/Dockerfile` |
| T4 | 280 | `benchmark/report.py` |
| T5 | 0 | the roadmap repository, `docs/benchmark/protocol.md` |
| T6 | 0 | the pilot's report |

The design adds no table and no service. It adds one private repository per trajectory and the
roadmap repository, all under the test account.

### 5. Terms

- arm: one way to build the roadmap: `bare`, `bare-review`, `skills` or `yesmerge`.
- skill set: a public collection of skills for Claude Code that a person installs as a plugin or
  as files, such as Superpowers.
- upstream: the public project whose code is the seed and whose later changes are the roadmap.
- seed: upstream's code at the seed commit, with the file of project facts, `./deploy` and
  `./verify`.
- roadmap: the ordered list of the 40 tasks, each with its text and its hidden tests.
- hidden test: a test of a task that calls the deployed app from outside, and that no arm can read.
- released task: a roadmap task that the driver already gave to the arm.
- trajectory: one run of one arm over the whole roadmap, in its own container and repository.
- block: one trajectory of each arm, started together.
- step: the work of an arm on one item, from the hand-over to the delivery or the step cap.
- checkpoint: one run of the hidden tests of every released task against the deployed app.
- production defect: one bug report that the driver filed.
- stop: an arm's request for a yes or a decision, which the driver answers at once.
- driver: the benchmark program on the host that hands out the items, answers the stops, grades and
  writes the records.
- list price: the cost of the tokens at the prices of `MODEL_PRICES`.
