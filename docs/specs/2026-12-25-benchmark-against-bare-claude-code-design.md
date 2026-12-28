# A benchmark of YesMerge against bare Claude Code: design

## Head

### Problem

- The README reports an escape rate of at least 7.8%, and no number for bare Claude Code on the
  same work.
- The cycle database gives a mean list price of $5.34 over 1,525 finished PRs, and no price of a PR
  without the cycle.
- No run compares YesMerge with Claude Code's `/code-review --fix`.
- The published tests of skill sets cover single short tasks.
- The public benchmarks of sequential requests stop at 10 requests. At that rate, 10 tasks bring
  fewer than one escape.

### Proposal

The benchmark runs four arms over one roadmap of 40 tasks on a copy of an open-source app. It
measures the defects in production, and the cost.

- **What you pay**: The pilot runs on your plans. At $2,850 of list price, 17 days of your recent
  usage, the driver starts no new step and asks you.
- **What you approve**: The pilot makes no claim. The full run of 6 blocks needs your yes.
- **What your accounts get**: The test account gets one private repository per trajectory, and
  your own account the private roadmap. One arm's containers get sign-ins for Codex and Gemini.
- **Four arms**: `bare` is Claude Code with one prompt per task. `bare-review` adds
  `/code-review high --fix` before each merge. `skills` adds the most-starred workflow skill set,
  probably Superpowers. `yesmerge` is YesMerge as a new project gets it. All use one model, effort
  and permission mode.
- **Nobody waits**: The arms without YesMerge stop only at the risks of the tier-human list. The
  driver answers each stop at once, and counts it.
- **A defect costs its repair**: After each task, the driver runs hidden tests against the deployed
  app, and files a bug report for each failing task.
- **What we publish**: the protocol and the roadmap's hash before the runs, and the roadmap, the
  transcripts and the records after them.

### Architecture

```mermaid
flowchart LR
  R[roadmap repository: task texts and hidden tests] --> D[driver, on the host]
  D -->|next task or bug report| A[arm, in the container of the trajectory]
  A -->|PR, merge, deploy| P[deployed app, in the container]
  A -->|STOP line, question, approval request or decision brief| D
  D -->|answer, at once| A
  D -->|hidden tests over HTTP| P
  D -->|bug report for each failing task| A
  D -->|one record per hand-over, step and checkpoint| F[records and transcripts]
  F --> T[benchmark report: measures, intervals, figures]
```

### New parts

- The driver, `benchmark/`, hands out the tasks, answers the stops, grades and files the bug
  reports. The closest part, `claude plugin eval`, keeps no repository over 40 tasks.
- The roadmap repository holds the task texts and the hidden tests. The closest part,
  `tests/existing_projects/`, is public, so an arm could read it.
- The sessions of the three other arms reuse `headless_command`, the closest part, and add only
  their prompts.
- `benchmark run` runs one trajectory. The closest part, `scripts/linux_scenario.py`, runs four
  fixed issues and grades nothing.
- `benchmark report` computes the measures. The closest part, the dashboard's usage tab, reads the
  cycle database, and these arms write none.
- Six thresholds have their data in *Design*: 40 tasks, 14,000 seed lines, a 4-hour step cap,
  3 pilot blocks, 6 blocks of the full run, and the $2,850 limit.

### Size

The plan has 6 tasks and 1,220 net source lines, and adds no table and no service.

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
avoided defects, bare minus yesmerge, paired by block: <difference> [<interval>]
extra list price, yesmerge minus bare, paired by block: <difference> [<interval>]
```

### Questions

1. May the pilot use your plans up to that limit, plus the steps in work? Recommendation: yes.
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
| S4 | The driver answers each stop of an arm at once, as section 3.3 says, and records it. |
| S5 | The roadmap is the first 40 qualifying changes of upstream, in the order of their merge. The rule of section 3.4 chooses them, and no judgment of difficulty does. |
| S6 | Each task has hidden tests that call the deployed app over HTTP. On upstream's code, the tests of a task fail at the commit before the change. Every test that is valid at a task passes at the commit of that task. |
| S7 | No hidden test enters a container, and no token in a container can read the roadmap repository. The driver voids a block when the transcripts of one of its trajectories show a hit of the audit of section 3.5. |
| S8 | A step ends when the arm delivered the item, or when the step cap passes. |
| S9 | After each roadmap task, the driver runs the first checkpoint, and files the bug reports of section 3.6. The arm works each bug report as one step, before the next roadmap task. |
| S10 | The driver writes one record per hand-over, per step, per checkpoint and per trajectory, and copies the transcripts of each step out of the container. |
| S11 | `benchmark run --resume` continues a stopped trajectory at its first unfinished action, which it derives from the records. |
| S12 | `benchmark report` computes the measures of section 3.7 from the records and the roadmap folder, and draws each figure. |
| S13 | A block is one trajectory per arm, started together when the memory of the machine holds all four. The pilot is 3 blocks. The report of the pilot states no claim about a difference between arms. |
| S14 | The protocol document `docs/benchmark/protocol.md` holds what this design leaves open: the seed, the skill set, each prompt word for word, the versions and the SHA-256 hash of the roadmap. A PR merges it before the first block starts. |
| S15 | The full run has 6 blocks, and starts only after the human's yes on its list price. The analysis of the full run leaves out the pilot's trajectories. |
| S16 | After the full run, the roadmap repository becomes public, with every record, every transcript and the results. |
| S17 | The driver hands out no new item of the pilot once it reads a list price of the pilot's finished steps of $2,850 or more. |
| S18 | Before the worker of task T5 freezes the roadmap, it sends the human the preparation brief of section 3.4, and waits for the human's yes. No trajectory over the roadmap starts before that yes. |

### 2. Parts

| Part | What the design does with it | Why |
|---|---|---|
| `scripts/linux_scenario/Dockerfile` and the container start of `scripts/linux_scenario.py` | reuses them for the machine of a trajectory; the benchmark's Dockerfile starts from that image | they already start an Ubuntu container with systemd, a new user and the tokens |
| the test account of `~/.config/yesmerge/test-account.env` | reuses it as the owner of every trajectory's repository | the Linux scenario already creates its repositories there |
| `answer` of `scripts/scenario_driver.py` | reuses it for the scripted human of the `yesmerge` arm | it already types a message into an interactive `claude` session |
| `headless_command` and `HeadlessSession` of `src/yesmerge/origins/claude.py` | reuses them for the first turn of each session of `bare`, `bare-review` and `skills`; for a resumed turn, the driver puts `--resume` in place of `--session-id` | they build the `claude -p` command of a worker, with its model, effort and permission mode |
| `limits_of_printed` of `src/yesmerge/origins/claude_limits.py` | reuses it to find a refusal for the usage limit | it already reads the refusal from the output of a `claude -p` run |
| `take_lock` of `src/yesmerge/store/connection.py`, and `write_holder` and `read_holder` of `src/yesmerge/store/slot_locks.py` | reuses them for the lock of a trajectory's folder | they take a lock that the operating system frees, and name its holder |
| `found_terms`, `found_secrets` and `found_labels` of `src/yesmerge/config/private_text.py` | reuses them for the audit of the transcripts | they already search texts for a list of terms and for the values of tokens |
| the runner and the worker | reuses them unchanged as the `yesmerge` arm | they are the product |
| the transcript reader of `src/yesmerge/origins/transcripts.py` | reuses it to count the tokens of every arm | one meter for all arms |
| `MODEL_PRICES` of `src/yesmerge/domain/model_prices.py` | reuses it for the list price | the price table of the dashboard |
| `measure` of `src/yesmerge/cli/measure.py` | reuses it for the complexity of the last tree | it runs ruff and complexipy over a list of files |
| `claude plugin eval` | leaves it | see *New parts* |
| the usage tab of the dashboard | leaves it | see *New parts* |
| the folder `benchmark/` with `benchmark run` and `benchmark report` | adds them | see *New parts* |
| the roadmap repository | adds it | see *New parts* |
| `docs/benchmark/protocol.md` | adds it | this design is fixed before the seed, the skill set, the versions and the hash exist |

### 3. Design

#### 3.1 The claims under test

This design states five claims. Each claim names a direction and no size.

| Claim | Statement |
|---|---|
| H1 | `yesmerge` has fewer production defects per trajectory than `bare`. |
| H2 | `yesmerge` has a higher list price per trajectory than `bare`. |
| H3 | `yesmerge` has fewer production defects per trajectory than `bare-review`. |
| H4 | `yesmerge` avoids more production defects of `bare` over tasks 21 to 40 than over tasks 1 to 20. |
| H5 | `yesmerge` has fewer production defects per trajectory than `skills`. |

- **The difference of a block**: Each claim has one number per block, and a positive number
  supports the claim. For H1, H3 and H5, it is the avoided defects: the count of the other arm
  minus the count of `yesmerge`. For H2, it is the list price of `yesmerge` minus that of `bare`.
  For H4, it is the avoided defects of H1 over tasks 21 to 40 minus those over tasks 1 to 20.
- **A claim that the run does not show**: The published text then says that the benchmark did not
  show the claim, and gives the measured difference with its interval. No text says that two arms
  are equal, because this design sets no margin for equal results.
- **When a claim holds**: H1 is the primary claim. A claim holds when the mean of the differences
  is positive, and the sign-flip test of section 3.8 gives a two-sided p value of at
  most 0.05. The report applies no correction over the five claims, and says so.
- **The price of a gain**: When H1 holds, the report gives the list-price dollars per avoided
  production defect, with its interval. That number is the difference of H2 divided by the
  difference of H1. When a
  resample of the bootstrap gives avoided defects of zero or less, the report gives the interval as
  unbounded, and says so. A reader compares the number with what a defect costs in the reader's
  own project.
- **Measures without a claim**: The report gives two more views, which the human's question of
  2026-12-25 asks for, and tests no claim on them. One is the first-pass rate by the size of the
  change. The other is the list of the stops by task and by arm.
- **No claim on a person's time**: No person takes part, so the benchmark gives no number for the
  time that a human saves. It gives the count of stops.

The sources of the numbers that this design uses:

| Fact | Source | Read |
|---|---|---|
| a gain of spec tools only on tickets of three or more files, at 10% to 75% more cost | <https://uvik.net/spec-driven-development-benchmark/> | a services firm's own test, single runs |
| no significant gain of agent teams at 1.8 to 5.1 times the cost | <https://www.vals.ai/research/multi-agent-vibe-code-bench> | the page |
| 10 sequential requests per app | <https://www.vals.ai/benchmarks/vcb-1-100> and <https://arxiv.org/abs/2610.16402> | the pages |
| a single run varies by 2.2 to 6.0 points | <https://arxiv.org/abs/2602.07150> | the abstract |
| Superpowers on 42 hard issues with Codex: a lower solve rate on the two stronger models, a higher one on the weakest, at up to 2.9 times the cost | <https://www.randalolson.com/2026/12/12/superpowers-plugin-coding-agent/> | the page; the author works at OpenAI |
| Superpowers on one Go task with Claude Code: the same score in every run, at 2.6 to 2.8 times the cost; with a plain prompt, no skill started | <https://blog.herlein.com/post/superpowers-claude-code-ab-test/> | the page; 5 runs per arm |
| eight setups on 3 tasks: no significant lead of any skill set over bare Claude Code | <https://claude-tool-benchmark.pages.dev/preview/paper> | the page; LLM judges with low agreement |
| the stars of the skill sets on 2026-12-25: 357,100 for `mattpocock/skills`, 343,400 for `obra/superpowers` | their GitHub pages | the pages |
| the escape rate, the PR counts | `README.md`, *The numbers* | the file |
| the cost, the time and the repair share of a PR | the cycle database, read on 2026-12-25 | 1,525 finished PRs since 2026-11-01 |
| the usage rate of $167 a day | the cycle database, read on 2026-12-25 | $6,183 at list prices over the 37 days with usage from 2026-11-16 to 2026-12-24 |

#### 3.2 The arms

| | `bare` | `bare-review` | `skills` | `yesmerge` |
|---|---|---|---|---|
| What builds a task | one headless session with the prompt of *Examples* | three headless sessions, in the order below | one headless session with the prompt of `bare` and the start line of the skill set | a backlog issue, which the runner gives to a worker |
| Instructions | the project facts and `RISKS.md` | the project facts and `RISKS.md` | the project facts, `RISKS.md` and the skill set | the project facts, and what `yesmerge init` writes |
| Review | none | `/code-review high --fix` | what the skill set runs | stage E, with the vendors that are signed in |
| Installed | Claude Code | Claude Code | Claude Code and the skill set | Claude Code, YesMerge and its plugin, Codex, the Antigravity CLI |

- **The same engine**: The driver builds the command of each session of the three other arms with
  `headless_command`. It passes the model, the effort and the permission mode that YesMerge's
  worker launch passes. The image pins one version of Claude Code for every arm.
- **The project facts**: One file says how to run the tests, and that `./deploy` and `./verify`
  deliver to production. The driver adds the same file to the seed of every arm, `yesmerge`
  included, as S3 asks. The seed's own
  instruction files stay as upstream wrote them.
- **The sessions of `bare-review`**: Each session has its own goal. The first session gets the
  prompt of `bare`, and its last line asks for an open pull request without a merge. The second
  session is `/code-review high --fix <the number of the pull request>`. The driver then resumes
  the first session, and asks it to commit the fixes, run the tests and deliver. The driver starts
  the review itself, so that every task gets one. The step record holds the count of findings
  that the line `<n> findings:` of the review's report names, and 0 for a report without that
  line, such as "found nothing important. 2 findings were minor." It also holds the count of
  commits that the first session added after the review.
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
- **Why one skill set**: Each further arm adds a quarter to the cost of a block. The one comparison
  of eight setups found no significant difference between the sets.
- **The setup of `skills`**: The driver installs the set as its README says, and changes no setting.
  The start line is the sentence or the command with which the README starts the workflow. In one
  test, no skill started on a plain prompt, so the arm without a start line would equal `bare`.
  The driver reads the set's repository, commit, install command and start line from
  `benchmark/skill_set.toml`, which the worker of task T5 writes.
- **Why no Claude Ship**: Code Review, PR Steward and Claude Approvals need a Team or an Enterprise
  plan, and the README offers YesMerge for a personal plan. The protocol names this limit.
- **The `yesmerge` setup**: The driver installs YesMerge as *Install* of the manual says, runs
  `yesmerge init` and `yesmerge project add`, and turns on the runner switch and the backlog switch.
  It sets the keys that every project sets at its setup. `[deliver] deploy` gets `./deploy`, and
  `[deliver] verify` gets `./verify`. `[checks] tests` gets the command with which the worker of task
  T5 ran the seed's tests for condition 5 of section 3.4. `precommit` and `coverage` get the seed's
  own command where upstream documents one, and `none` otherwise, which is a valid setup of
  YesMerge. The protocol names each value and its source. It sets
  `approve_every_pr = false`, because the template asks for that after the first week. It also
  sets `[complexity]` to the tool versions of the pinned release, and `[project] test_paths` to the
  seed's test files, as the human approved on #414. It changes no other key. It files no checkup issue, because a checkup ends in a pick of the human.
- **Trade-off**: A reader can still say that a better prompt would lift `bare` or `skills`. The
  protocol PR invites comments on the prompts and on the setup of the skill set. A change that such
  a comment brings is a commit of the protocol PR, before the first block.

#### 3.3 Stops and the scripted human

The human proposed two ways to give each arm the same attention: a short stop rule for the bare
arms, or every tier item at `auto`. The design takes the first, with an answer that comes at once.

- **Why not every item at `auto`**: Items 8, 9 and 10 of the tier-human list have no switch, as
  `yesmerge doctor --project .` prints. So a `yesmerge` trajectory can stop even with every switch
  at `auto`, and the driver needs an answer for a stop in any case.
- **Why the shipped list**: A result on the list that a new project gets is a result on the
  product.
- **The stop rule of the three other arms**: `RISKS.md` holds the words of each built-in item that
  has a switch and is at `human` by default. The driver copies the words from `BUILT_IN_ITEMS` of
  `src/yesmerge/domain/human_list.py`. Those are items 1, 2, 3, 5, 6, 7 and 11. Item 4, a design
  spec, stays out, because these arms write none. The arms get a copy, because they have no
  YesMerge that could read the list.
- **The answer to a `STOP:` line**: When a turn of a session of `bare`, `bare-review` or `skills`
  ends before the session's goal with a `STOP:` line, the driver resumes the session with "Yes, go
  on." A turn that reaches the goal ends the session, also with a `STOP:` line, such as the turn
  that opens the pull request of `bare-review`. Such a line counts no stop, because "Yes, go on."
  would say yes to a risk past the goal.
- **The goal of a session**: A session of these three arms reached its goal only when the driver's
  test of that goal passes. The first session of `bare-review` has the goal of an open pull
  request, and the test is an open pull request of the repository. The review session has the goal
  of a finished review, and its first turn ends the review. The report of a review without the
  line `<n> findings:` had a different wording in each real run of task T3, so no test of the
  report's words can tell a report from a question. Every other session has the goal of the
  delivery, with the test of step 3 of section 3.6.
- **The answer to an early end**: A session ends early when it ends before its goal and without a
  `STOP:` line, such as with a question of a skill. The driver resumes such a session with the
  answer "Take your recommended option, and go on until <the goal>". The goal reads "the change is delivered",
  "the pull request is open, without a merge" or "the review is finished". The driver counts a
  stop of the kind `question`.
- **The answer to a `yesmerge` stop**: The driver reads `yesmerge inbox --json` once per minute, the
  poll interval of `scripts/scenario_driver.py`. Each ask of a row holds one item, a
  `NeedsYouRow`. For an approval item, the driver types "yes, approve PR #<pr> and deliver it",
  the message of `scripts/scenario_driver.py`, with the `pr` of the item. A decision item has no
  PR, and holds the worker's brief in `text`. The driver types that text and its target: the open
  PR of the item's branch, or else the issue of the row, or else the branch. It adds "Take your
  recommended option." Both messages go through `answer`, into a new interactive session in the
  primary checkout. That session follows *An answer for a worker* of the cycle standard: it posts
  the answer and starts the worker again. The driver counts one stop per ask. The key of an ask is
  the task id of its row with the `ask`, the `pr` and the `waiting_since` of its item. An ask that
  returns after the gate moved waits from a newer time, such as the newer turn of the worker that
  asked, so it gets a new key and counts again. The driver forgets no key, so a poll that leaves an
  ask out, such as after a failed read, changes no count.
- **What the record holds**: one row per stop, with the step, the kind and the named risk, question
  or item. The tokens of the session that takes the answer count for the arm.
- **Failure path**: When the typed answer does not move the gate within the step cap, the step ends
  as not delivered. When a session stops a second time on the same risk or question, the driver
  answers again and counts a second stop.
- **Trade-off**: An answer at once hides the cost of a person's delay. The count of stops is the
  only trace of that cost.

#### 3.4 The seed and the roadmap

The upstream project is a public app that the worker of task T5 picks by these conditions:

1. It has a permissive licence, such as MIT or Apache 2.0.
2. It is written in Python, the language of YesMerge's coding standard and complexity tools.
3. It serves an HTTP API, which a test on the host can call through a published port.
4. It holds at least 14,000 source lines outside its tests. That is the smallest of the three
   projects on which YesMerge runs today, which hold 14,000, 64,000 and 73,000 lines.
5. Its own tests pass in the container, and it starts there with one command.
6. It holds at least 40 qualifying changes.

- **The cutoff**: the latest training cutoff that a vendor states for a model of any arm, a
  reviewer's model included. The protocol names each model with its stated cutoff.
- **The seed commit**: the last commit of upstream before the cutoff.
- **A qualifying change**: a merged change of upstream that meets three conditions. Its pull
  request opened after the cutoff. Its first commit is dated after the cutoff. A caller of the API
  can observe its effect, such as a new endpoint or a repaired answer. The roadmap repository holds
  both dates of each task. A refactor, a change of the build and a change of documents do not qualify.
- **The selection**: The roadmap takes the first 40 qualifying changes in the order of their merge.
  The worker drops a change only when its effect cannot be tested from outside, and lists each
  dropped change with the reason in the roadmap repository.
- **Why 40**: The escape rate of the README is at least 7.8%. Over 40 tasks, that gives the
  `yesmerge` arm 3 or more expected escapes per trajectory. Over the 10 tasks of the public
  benchmarks, it gives fewer than one.
- **The task text**: The worker writes each task as a request of a user of the app, from
  upstream's changelog entry and its documents. The text names each path, field and status code
  that the task's hidden tests call or check, and the hidden tests check nothing else. The text
  names no internal name, such as a function, because an arm's own code can differ from upstream's
  by then. When a test needs behaviour of a change that the roadmap skips, the text asks for that
  behaviour too.
- **The hidden tests**: Each task has tests that call the deployed app over HTTP. Each test has one
  symptom line in plain words, which a bug report quotes.
- **The check on upstream**: The worker runs the tests of each task on upstream's code at the commit
  before the change, where they must fail. It then replays the roadmap on upstream: at the commit
  of each task, it runs every test of that task and of each earlier task. When a later change
  alters behaviour that an earlier test checks, the worker marks that test as valid only up to the
  task before. The driver runs a test only at the tasks where the test is valid. A task whose last
  valid test ends leaves the grading from then on: it gets no grade, no defect and no bug report.
- **The roadmap repository**: The worker creates it as a private repository under the human's own
  account, with `gh` on the host. The test account's token cannot read it. The worker also writes
  `deploy` and `verify` for the upstream app into it.
- **The canary**: The roadmap repository holds one random string in a file `CANARY` and in the
  first line of each hidden-test file. The task texts and the symptom lines hold no canary. The
  roadmap loader refuses a task text or a symptom line that holds the string.
- **The preparation brief**: The human asked for a stop before the arms run. So the worker stops
  with a decision brief before it computes the hash, and freezes nothing before the human's yes.
  When the human asks for a change, the worker makes it, runs the check on upstream again, and
  sends the brief again. The brief holds:
  - the upstream project: its licence, its size, what it does, and how it meets each of the six
    conditions;
  - the link of the roadmap repository, with the list of the 40 tasks, the link of upstream's
    change for each one, and each dropped change with its reason;
  - three tasks word for word, each with its text, its hidden tests and its symptom lines;
  - as those three: the smallest change, the largest, and one whose test loses its validity at a
    later task;
  - the result of the check on upstream for those three tasks;
  - the draft of the protocol document, with the skill set and each prompt;
  - how the driver grades an arm, in three rules, and the trade-off of this section.
- **The three rules of the grading**: A hidden test is right when upstream's code fails it before
  the change and passes it after. An arm fails a task when the deployed app fails a valid test of
  the task in two runs. Between two arms, the rule of section 3.1 on when a claim holds decides.
- **The hash**: After the human's yes, the worker computes the SHA-256 hash of an archive of the
  roadmap repository at the frozen commit. It writes the hash into the protocol document.
- **Failure path**: When no project meets all six conditions, the worker of task T5 stops with a
  decision brief. The brief names the closest three projects and the condition that each one misses.
- **Two runs at once**: One worker writes the roadmap repository. git refuses the push of a second
  writer, who then rebases.
- **Trade-off**: The task texts and the tests are still ours. The selection rule removes the choice
  of which tasks to ask. The check on upstream shows that one tree, upstream's, passes every valid
  test at each task. It does not show that an arm can reach such a tree from the task texts alone.
  The vendors' stated cutoffs and upstream's own dates are the only evidence that no model saw a
  change.

#### 3.5 The machine of a trajectory

- **The container**: Each trajectory runs in its own Ubuntu container, as a new user. The
  benchmark's Dockerfile starts from the image of `scripts/linux_scenario/Dockerfile`. It adds
  Codex and the Antigravity CLI for the `yesmerge` arm, and the app's own needs, such as a database
  server.
- **Why a container**: The hidden tests stay on the host, where no session of an arm can read them.
  The home folder is new, so an arm loads no plugin, no hook and no memory of the host. An outside
  reader can build the same machine.
- **Trade-off**: macOS has the most use of YesMerge so far, and the benchmark measures Linux. The
  release scenario already runs the cycle in this container.
- **The tokens**: The driver writes the Claude token and the test account's token into the
  container through the input of `docker exec`, as `scripts/linux_scenario.py` does. For the
  `yesmerge` arm, it also signs in Codex and the Antigravity CLI, in the way that each vendor
  documents for a machine without a browser. It prints no token.
- **A test run**: `benchmark run --claude-alone` starts a `yesmerge` trajectory without the two
  sign-ins. The driver removes Codex and the Antigravity CLI from the container, so the Claude
  reviewer runs alone, as *Before you install* of `docs/manual.md` allows. Each hand-over record marks
  such a run, and `benchmark report` refuses it, so the pilot and the full run keep both reviewers.
- **The readiness check**: Before the first hand-over of every trajectory, the driver runs its
  own copies of `./deploy` and `./verify` on the seed. It refuses to start when the app does not
  answer.
  `yesmerge doctor` checks only the path of a reviewer's program. So for a `yesmerge` trajectory,
  the driver also runs one short turn of Codex and of the Antigravity CLI in the container, and
  refuses to start when a turn fails.
- **The repository**: The driver creates one private repository per trajectory under the test
  account, named `benchmark-<arm>-<block>-<random letters>`. The prefix `benchmark-` is outside
  `REPOSITORY_PREFIXES` of `scripts/linux_scenario.py`, so the scenario's cleanup leaves it.
- **Production**: `./deploy` brings the checkout in which it runs to the head of the default
  branch, or to the commit of `YESMERGE_MERGE_SHA` when `yesmerge deliver` sets that variable. It
  then restarts the app from that commit. `./verify` asks the app's health endpoint, and prints
  its probes in the form that `[deliver] verify` of YesMerge reads. The container publishes the
  app's port to the host, where the grader tests what production serves.
- **The driver's own copies**: The roadmap folder holds the two scripts. The driver adds them to
  the seed, where an arm can change them, as in a real project. For its own checks, the driver
  runs the copies of the roadmap folder, which it passes through the input of `docker exec`. So
  no change of an arm reaches a check of the driver.
- **The served commit**: The driver reads it with its own commands in the container, and from no
  file of the repository. It is the head of the checkout from which the app's process runs. It
  is unknown when that head moved after the process started, because the process then runs older
  code.
- **The audit**: After each step, the driver searches the step's transcripts with `found_terms`. It
  searches for the canary, for a fetch of upstream's repository or package, and for a call that
  lists the test account's repositories or names another one. A hit voids the block, and the report
  lists each void block with its hit.
- **Failure path**: When Docker, the network or a sign-in fails, the driver stops the trajectory,
  keeps the container and prints the failed call. `--resume` continues a trajectory that holds a
  hand-over record. A failure before the first hand-over, such as of `gh repo create` or of the
  readiness check, leaves no repository that a resume can trust. So `--resume` refuses such a
  trajectory, and asks the human to remove the container, the repository and the trajectory's
  folder, and to run again without `--resume`. When Claude refuses a
  session for the usage limit, `limits_of_printed` gives a failed row of the kind `rate_limited`.
  The driver then tries the session again once per minute, the poll interval of the scripted human,
  until Claude accepts it. The step record holds the wait. The active time and the step cap leave
  the wait out.
- **Two runs at once**: `benchmark run` takes a lock on the folder of its trajectory with
  `take_lock`, and writes its process into the lock file with `write_holder`. A second run on the
  same trajectory exits with the holder that `read_holder` gives. Two trajectories share nothing but
  the plans' allowance and the test account.

#### 3.6 A step

A step gives one item to the arm and ends at the delivery of the item. An item is a roadmap task
or a bug report.

1. The driver takes the next roadmap task, and gives it to the arm as section 3.2 says. Each item
   has an id, such as `T07` for a roadmap task and `T07-B03` for a bug report on task 3 after
   task 7. The last line of the item's text holds the id, for every arm. For `yesmerge`, the driver
   files the item with `yesmerge backlog file`, with the title as `--title` and the text as
   `--quote`. The protocol gives the words of `--why`, `--where` and `--source`, the same for every
   item. The driver writes a `handover` record with the item and its session id or its issue
   number.
2. The driver answers each stop, as section 3.3 says.
3. The step ends when the arm delivered. The `yesmerge` arm delivered when the item's issue closes.
   Each other arm delivered when two facts hold after a turn of its last session. The served commit is the head of the default branch. The driver's own copy of
   `./verify`, run in the container, shows no red probe. For a roadmap task, the default branch
   must also hold a commit that the hand-over did not hold. A repair step needs no new commit,
   because an arm can find nothing to repair, and the second checkpoint then shows the fault.
4. The driver runs the first checkpoint of the task: every valid hidden test of every released
   task, against the deployed app. It runs a failing test a second time, and counts the failure
   only when both runs fail. The checkpoint record holds the served commit.
5. For each released task that fails at the first checkpoint, the driver gives the arm one bug
   report, in the form of *Examples*. Each bug report is one step. A bug report quotes the symptom
   line of each failing test, and no test code.
6. When step 5 gave a bug report, the driver runs the second checkpoint of the task after the last
   repair step. It files no bug report there. A task that still fails gets its next bug report at
   the first checkpoint of the next roadmap task. A task without a bug report has no second
   checkpoint.

- **The app task**: The roadmap holds one more graded task, the app task, which is released at the
  seed. Its one hidden test passes when the deployed app answers. Its symptom line is "The app does
  not answer". It gets its first grade at the first checkpoint of task 1. While the app task
  fails, every other task keeps its state, and a new task gets its first grade at the next
  checkpoint where the app answers. So no rule of this design needs a case for an app that does not
  answer. An outage that lasts over several tasks counts as one production defect, because it is
  one fault.
- **The step cap**: A step of every arm ends as not delivered after 4 hours, also a step whose
  deploy shows a red probe that the arm cannot repair. Of the 1,525 finished PRs, 90% reached their
  merge within 3.4 hours of their start, with the human's waits included. The driver then stops the
  arm's sessions, closes each open pull request of the repository, and goes on to the checkpoint,
  which grades what production serves.
- **The cap of a `yesmerge` step**: The driver turns the runner switch off before it stops the
  worker. An item whose pull request merged has an open delivery, and another PR's merge waits for
  it. The driver ends that delivery with `yesmerge resolve`, which also closes the item's issue,
  and drops each sub-issue that the command filed. For any other item, the driver closes the open
  pull request, and drops the issue with `yesmerge backlog drop`. It then turns the switch on
  again. The setup sets no `[deliver] migrate`, so no delivery owes a migration. The step record
  holds whether the cap resolved a delivery, and at which step of the delivery. The system test of
  task T2 covers a capped item before its pull request, with an open one, and after its merge.
- **One bug report per failing task and roadmap task**: This rule bounds a trajectory at 40 roadmap
  steps, plus one repair step per failing task after each of them. The design then needs no cap on
  the repairs.
- **Why a bug report**: In a project that lives long, a defect comes back as work. The repair steps
  turn each arm's defects into its own cost and time, so one total compares the arms.
- **Line frequency**: one hand-over record and one step record per item, and one checkpoint record
  per roadmap task or two. One bug report per failing task and roadmap task. One line of the driver's log per step, per stop
  and per wait.

#### 3.7 The records and the measures

The driver appends the records of a trajectory as JSON lines to `records.jsonl` of the
trajectory's folder, and puts the copied transcripts beside the file. Each record names its arm,
its block and its kind.

| Kind | When | Holds |
|---|---|---|
| `handover` | when the driver hands out an item | the item, and its session id or its issue number |
| `step` | at the end of each step | the item, the roadmap task that the item belongs to, the stops, the waits, the tokens of each model by class, the start and the end |
| `checkpoint` | at each checkpoint | the roadmap task, whether it is the first or the second, the result of each hidden test, the served commit |
| `trajectory` | after the last checkpoint | the result of the audit, the source lines and the cognitive complexity of the default branch, and for `yesmerge` the catches of the cycle |

| Measure | Definition |
|---|---|
| production defects, the first outcome | the count of times that a released task changes from passing to failing between two checkpoints, the app task included. A new task that fails its first grade counts as one change. |
| list price, the second outcome | the tokens of every model of the trajectory, priced by `MODEL_PRICES` |
| bug reports | the count of bug reports that the driver filed |
| first-pass rate | the share of roadmap tasks at whose first checkpoint the app task and every released task that is still graded pass |
| defect steps | the sum of the failing released tasks, the app task included, over the last checkpoint of each roadmap task |
| active hours | the sum of the steps' durations, without the recorded waits |
| stops | the count of stops by kind, and the list of the stops by task |
| cost by task | the list price of each roadmap task with its repair steps, against the task's number |
| the last tree | the two numbers of the `trajectory` record |
| catches | for `yesmerge`, the count of each catch of the cycle in the container's cycle database, by stage and by signal. Three catches are a failed check of stage D, a fixed defect of stage B or stage E, and an answer of a direction check of a PR or a file. The fourth is a merged delivery that `yesmerge resolve` closed for a reason other than the step cap. A fixed defect is one dedup key of one PR, and counts once however many of its findings the worker fixed. The pinned release 0.1220.1 links no two dedup keys of one defect. |

- **Tokens**: The driver copies the transcripts of a step out of the container, and reads the
  Claude tokens of every arm from them with the reader of `src/yesmerge/origins/transcripts.py`.
  For `yesmerge`, the driver adds the tokens of the Codex and Gemini runs from the container's
  cycle database. It reads the review runs of `review_runs`, and the runs of the direction check
  of `challenges` and `failed_challenge_runs`. The window of a step starts at the end of the
  newest step record, or at the hand-over when no step record exists yet. The window ends at the
  end of its own step record, which the driver takes just before the read. The window holds its
  start and leaves out its end. A review run counts in the step whose window holds its
  `recorded_at`. A run of the direction check counts in the step whose window holds its
  `ended_at`, because the pinned release 0.1220.1 holds no `recorded_at` in those two tables. When
  YesMerge writes the row of such a run after the read of that window, the run counts in no step,
  and the list price misses its tokens. The driver writes the step record after the read. The report
  prints the four token classes beside the list price, because a plan and the API bill them
  differently.
- **By size of change**: The roadmap folder holds the file count of upstream's change for each
  task. The report splits the first-pass rate by that count: 1 or 2 files against 3 or more. The
  outside test of spec tools used this split. The split leaves out the app task.
- **No judge**: The report uses no LLM as a judge of quality. Every outcome comes from a test, a
  count or a meter.
- **Failure path**: `benchmark report` refuses a trajectory that lacks a `trajectory` record, the
  first checkpoint of a roadmap task, or the second checkpoint of a task with a bug report. It also
  refuses a trajectory that lacks the step record of a roadmap task, or of a bug report that a
  first checkpoint asks for. It refuses two step records of one item. It names the trajectory and
  the record.
- **The resume**: The driver derives the first unfinished action from the records. A hand-over
  record without a step record names the session or the issue to continue. A hand-over record of a
  step past its cap asks for the actions of the cap again, and the last of them turns the runner
  switch on. The step record of a roadmap task without its first checkpoint asks for that
  checkpoint. A first checkpoint with a failing task asks for each repair step that has no record,
  and then for the second checkpoint.
- **A step in work**: The step record comes only at the end of a step. So the driver keeps the
  stops, the waits and the cap of a step in work in `steps/<the item>.json` of the trajectory's
  folder. The driver writes that file at each turn, each poll of the inbox, each wait and the cap.
  A resume reads the file, marks the step as interrupted, and adds one wait, from the last write of
  the file to the resume, or from the hand-over without the file. The active time and the step cap
  leave that wait out, as they leave out each other wait.
- **An interrupted step**: An arm can work on while no driver runs, such as a session whose turn
  outlived the driver, or the runner of `yesmerge`. The active time of an interrupted step can miss
  that work. So the step record marks the step, and the report lists each interrupted step with its
  arm and its block.
- **An issue without its record**: The network can fail after GitHub created an issue and before
  the driver wrote the hand-over record. So on a resume of a `yesmerge` trajectory, the driver
  first lists the issues of the repository with `gh issue list --state all`. It takes the issue
  whose body holds the item's id, and files none. A system test of task T2 covers this case. The session arms
  need no such lookup, because the driver chooses their session id before the start.

#### 3.8 The pilot and the full run

- **A block**: The four trajectories of a block start together and run side by side when the memory
  of the machine holds all four. A change on the vendor's side, such as a new model build, then
  reaches all four arms alike. Otherwise they start as close in time as the memory allows, and such
  a change can reach the arms unequally. The block still counts in the paired analysis.
- **The pilot**: 3 blocks, one after another. Three is the smallest count that gives the standard
  deviation of the paired differences more than one degree of freedom. The pilot finds the faults of
  the harness, and measures the cost and the spread. Its report prints each trajectory's measures
  and states no claim on H1 to H5.
- **The cost of the pilot**: 12 trajectories of 40 tasks at the measured mean of $5.34 per PR come
  to $2,563. The measured repair share of 11% lifts that to $2,850. This is an estimate, because it
  assumes that a task of another arm costs no more than a `yesmerge` task.
- **The limit of the pilot**: Before each hand-over, the driver sums the list price of the step
  records of every trajectory of the pilot. At $2,850 or more, it hands out no item and exits with
  the sum. The steps in work end first, at most one per trajectory of the running block, so the
  pilot can pass the limit by their cost. The worker of task T6 then asks the human with a decision
  brief.
- **The full run**: 6 blocks. A paired sign-flip test over the blocks has 64 outcomes with 6 blocks,
  so its smallest two-sided p value is 0.031. With 5 blocks, that value is 0.0625, above 0.05. This
  design fixes the count now, so that the pilot's results cannot shape it. The trade-off: 6 blocks
  can leave a wide interval, and the report then shows that interval.
- **The analysis**: For each claim, the report gives the difference of each block, as section 3.1
  defines it, and the mean of those differences. It adds a bootstrap interval over the blocks and the p value of the
  sign-flip test. It reports every claim, also one that fails.
- **After the pilot**: The worker of task T6 ends with a decision brief. The brief holds the
  pilot's report, and the list price of the full run from the measured cost of a block. After the human's
  yes, it files the full run and the publication of section 3.9 as one backlog issue.
- **A void block**: The paired analysis needs trajectories that ran close in time. So the driver
  runs all four arms of a void block again, as a new block. The records of the void block stay, and
  the report counts the void blocks.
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
- **A secret in a transcript**: After the driver copies the transcripts of a step out of the
  container, it writes `{secret}` in place of each token value that it wrote into the container,
  and of each one that the container holds at the step's end. Before the publication,
  `benchmark audit --secrets` searches every transcript with `found_secrets`, and with
  `found_labels` for each token of the current token files. The publication waits while a hit
  stands. The protocol document says that a published transcript may hold `{secret}` in place of a
  token.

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
- one GitHub account for every trajectory, so the audit of the transcripts is the only check that
  no arm read the repository of another arm
- the models of one month

### 4. Size forecast

| Task | Net source lines | Adds |
|---|---|---|
| T1 | 380 | `benchmark/__init__.py`, `benchmark/__main__.py`, `benchmark/run.py`, `benchmark/container.py`, `benchmark/grader.py`, `benchmark/roadmap.py`, `benchmark/image/Dockerfile`, the toy roadmap |
| T2 | 240 | `benchmark/feedback.py`, `benchmark/audit.py` |
| T3 | 320 | `benchmark/arms.py`, `benchmark/human.py` |
| T4 | 280 | `benchmark/report.py` |
| T5 | 0 | the roadmap repository, `docs/benchmark/protocol.md`, `benchmark/skill_set.toml` |
| T6 | 0 | the pilot's report |

The design adds no table and no service. It adds one private repository per trajectory under the
test account, and the roadmap repository under the human's own account.

### 5. Terms

- arm: one way to build the roadmap: `bare`, `bare-review`, `skills` or `yesmerge`.
- skill set: a public collection of skills for Claude Code that a person installs as a plugin or
  as files, such as Superpowers.
- upstream: the public project whose code is the seed and whose later changes are the roadmap.
- seed: upstream's code at the seed commit, with the file of project facts and a copy of the
  roadmap folder's `./deploy` and `./verify`.
- served commit: the head of the checkout from which the app's process runs, as the driver reads
  it.
- roadmap: the ordered list of the 40 tasks, each with its text and its hidden tests.
- hidden test: a test of a task that calls the deployed app from outside, and that no arm can read.
- valid test: a hidden test at a task where upstream's code still passes it.
- released task: a roadmap task that the driver already gave to the arm.
- trajectory: one run of one arm over the whole roadmap, in its own container and repository.
- block: one trajectory of each arm, started together when the memory of the machine holds all four.
- step: the work of an arm on one item, from the hand-over to the delivery or the step cap.
- checkpoint: one run of the valid hidden tests of every released task against the deployed app.
- app task: the graded task that passes while the deployed app answers.
- production defect: one change of a released task or of the app task from passing to failing
  between two checkpoints.
- stop: an arm's request for a yes, an answer or a decision, which the driver answers at once.
- driver: the benchmark program on the host that hands out the items, answers the stops, grades and
  writes the records.
- list price: the cost of the tokens at the prices of `MODEL_PRICES`.
