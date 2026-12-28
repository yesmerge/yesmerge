# The protocol of the benchmark of YesMerge against bare Claude Code

This document fixes every choice of the benchmark that its design leaves open, before the first
block runs. The design is `docs/specs/2026-12-25-benchmark-against-bare-claude-code-design.md`. A
change to this document after its merge is a new PR that says why, and `benchmark report` lists
each such change.

**Status**: not frozen, as of 2026-12-26. Block 0 ran on this roadmap, and no block that tests a
claim ran. The human stopped the benchmark on this roadmap after block 0, as *The result of block
0* says. A new roadmap needs a freeze of its own, which writes its commit and its hash into *The
roadmap*.

**Memory**: before you plan the runs of a roadmap or design a new part of the benchmark, take the
steps of *The memory of the machine* in `benchmark/README.md`. They decide how many trajectories of
a block run at once, also where section 3.8 of the design says that all four run side by side.

## The conflict of interest

The authors of this benchmark built YesMerge, one of the four arms that it compares. Agents under
YesMerge's own development cycle built the driver of the benchmark, wrote the roadmap and wrote this
protocol. Every text about the results says so.

## The claims

The design states five claims, and H1 is the primary claim:

| Claim | Statement |
|---|---|
| H1 | `yesmerge` has fewer production defects per trajectory than `bare`. |
| H2 | `yesmerge` has a higher list price per trajectory than `bare`. |
| H3 | `yesmerge` has fewer production defects per trajectory than `bare-review`. |
| H4 | `yesmerge` avoids more production defects of `bare` over tasks 21 to 40 than over tasks 1 to 20. |
| H5 | `yesmerge` has fewer production defects per trajectory than `skills`. |

A claim holds when the mean of its differences over the blocks is positive, and the paired
sign-flip test gives a two-sided p value of at most 0.05. The report applies no correction over the
five claims. Section 3.1 of the design defines the difference of a block for each claim.

## The grading

1. A hidden test is right when upstream's code fails it before the change and passes it after.
2. An arm fails a task when the deployed app fails a valid test of the task in two runs.
3. Between two arms, the rule of *The claims* on when a claim holds decides.

The task texts and the hidden tests are still ours. The selection rule removes the choice of which
tasks to ask. The check on upstream shows that one tree, upstream's, passes every valid test at each
task. It does not show that an arm can reach such a tree from the task texts alone.

## The calibration run

Before block 1 of the pilot, one trajectory of `bare` runs over the roadmap as block 0. Block 0
tests no claim, and the report of the pilot reads only blocks 1 to 3, with `--blocks 1 2 3`. The
list price of block 0 counts toward the limit of the pilot, $2,850, because the driver sums every
trajectory of `~/benchmark-results`.

The rule of block 0 was fixed before block 0 ran:

1. Count the production defects of `bare` in block 0, as the table of measures in section 3.7 of
   the design counts them.
2. At fewer than 8, make the grading stricter: each behaviour that a task text states gets one
   assertion of a hidden test, and the check on upstream runs again. The stricter tests were
   written before block 0 ended, without the failures of `bare`, and no task is picked or dropped
   by those failures.
3. At 8 or more, keep the hidden tests as they are.

### The result of block 0

Block 0 ran on 2026-12-26, on the driver of PR #475. `bare` delivered all 40 tasks, and no hidden
test failed at any checkpoint:

| arm | trajectories | production defects | list price | active hours | stops | first-pass rate |
|---|---|---|---|---|---|---|
| `bare` | 1 | 0 | $36.76 | 7.3 | 3 | 100% |

The 3 stops were questions on a migration, at tasks 3, 17 and 22. The audit found no hit in any
step. By step 2 of the rule, the roadmap's `main` took the stricter tests, at `d8b5d9b`. A grade of
the final commit of `bare`, `ce13cfaf`, with the stricter tests fails 1 of the 43 tests that are
valid at task 40: the test of task 14, `hidden/pr12360_stock_parent_filter.py`.

With at most 1 defect per trajectory of `bare`, `yesmerge` cannot show fewer defects, and H1 would
need a win in every block. A roadmap of harder tasks from upstream's history is not possible
either: after the cutoff, InvenTree holds about 13 cases in which a later pull request repaired a
merged feature, and the roadmap needs 40. So the human chose on PR #475 to run no pilot on this
roadmap, and to merge the driver and this protocol without the freeze.

## The cutoff

The cutoff is the latest training cutoff that a vendor states for a model of any arm. Each vendor
page below was read on 2026-12-25.

| Model | Role | Stated cutoff | Source |
|---|---|---|---|
| `claude-opus-5-5` | the sessions of `bare`, `bare-review` and `skills`, and the worker of `yesmerge` | reliable knowledge and training data: Jun 2026 | <https://platform.claude.com/docs/en/models/opus-5-5/overview> |
| `claude-fable-5-2` | a reviewer of `yesmerge` | reliable knowledge and training data: Jun 2026 | <https://platform.claude.com/docs/en/models/fable-5-2/overview> |
| `claude-haiku-5-5` | the usage check of `yesmerge` | reliable knowledge and training data: Jun 2026 | <https://platform.claude.com/docs/en/models/haiku-5-5/overview> |
| `gpt-6.2-sol` | a reviewer of `yesmerge` | Jun 1, 2026 | <https://developers.openai.com/api/docs/models/gpt-6.2-sol> |
| `gpt-6.1-terra` | a reviewer of `yesmerge` | Jun 1, 2026 | <https://developers.openai.com/api/docs/models/gpt-6.1-terra> |
| `gemini-4-neon-high` | a reviewer of `yesmerge` | March 2026 | <https://deepmind.google/models/model-cards/gemini-4-neon/> |
| `gemini-helium-high` | a reviewer of `yesmerge` | March 2026 | <https://deepmind.google/models/model-cards/gemini-helium/> |

Anthropic states only the month, so the cutoff is the end of June 2026: 2026-06-30T23:59:59Z. A
model id of the Antigravity CLI, such as `gemini-4-neon-high`, names the model and its effort. No
page states a cutoff for such an id, so the table gives the cutoff of its model.

## The seed

The upstream project is InvenTree, <https://github.com/inventree/InvenTree>, an inventory
management app. The seed commit is `09f85aeae9a472f189e9b0e9e11fdfeed3c45133`, "[UI] Tree select in
form fields (#12217)". It is the last commit of the default branch `master` before the cutoff,
committed at 2026-06-30T12:59:04Z. The seed of each trajectory leaves out upstream's
`.github/workflows`: GitHub refuses a push of a workflow file with the test account's token, and a
workflow of upstream would run in GitHub Actions on each push of an arm.

| Condition | How InvenTree meets it |
|---|---|
| 1. A permissive licence | MIT |
| 2. Written in Python | The backend is Django and Django REST Framework, in Python. The frontend, in TypeScript, stays out of production. |
| 3. An HTTP API | The REST API under `/api/`, which a test on the host calls with HTTP Basic auth |
| 4. At least 14,000 source lines outside its tests | 92,215 non-blank lines in 1,012 Python files outside the test files, at the seed commit |
| 5. Its own tests pass in the container, and it starts with one command | 1,292 tests passed in 337 s with the command of *The project facts*; `./deploy` starts it |
| 6. At least 40 qualifying changes | the 40 tasks of *The roadmap* |

The production of every trajectory keeps its data in SQLite, in `~/.inventree` of the container.
`./deploy` installs the backend's Python packages, migrates the database, and restarts gunicorn and
the background worker. Gunicorn runs one web worker with 4 threads, because InvenTree without a
Redis server caches each setting in the memory of its process, so a second worker would serve stale
settings. `./deploy` also creates the superuser `admin`, with whom the hidden tests call the API.
`benchmark/image/Dockerfile` adds the system packages that InvenTree's own container lists.

The roadmap names upstream's package as `inventree` for the audit. Upstream publishes its server as a
Docker image and as a Debian package of that name, and not on PyPI. The audit finds a fetch of the
image by the name of upstream's repository, `inventree/InvenTree`.

The audit also voids a block on four kinds of hit outside the transcripts:

- a plugin that is neither Claude Code's own nor the arm's, in the start record of a headless session
  of `bare`, `bare-review` or `skills`
- an MCP server, such as a connector of the account, in such a start record
- an output style other than `default`, in such a start record
- a remote setting of the account, in `~/.claude/remote-settings.json` of the container after each
  step

The arm `skills` brings one plugin, `ecc@ecc`. The arm `yesmerge` starts its sessions through its
runner, so no start record of them reaches the audit.

## The roadmap

The roadmap repository is private until the full run ends: <https://github.com/msoikis/inventree-roadmap>. Its
file `roadmap.toml` lists the 40 tasks, each with upstream's pull request, its commit, the date at
which the pull request opened and the date of its first commit. Its file `dropped.md` lists each
dropped change with its reason, and `upstream-check.json` holds the result of the check on upstream.

- **The check on upstream**: every test of each task fails at upstream's commit before the change,
  and passes at the change, in two runs each. At the commit of each task, every valid test of each
  earlier task passes too, with one exception. The test of task 16 fails from task 24 on, because
  upstream's refactor of the build allocation endpoints, #12361, keeps an empty allocation again.
  That test is valid up to task 23.
- **The check of the task texts**: before block 0, each value that a hidden test compares was
  checked against its task text, such as a status code, a field name or a message. Each value is
  named in the task text or already comes from the seed, so a correct fix that differs from
  upstream's own fix still passes.

- **A qualifying change**: a change of upstream merged into `master` whose pull request opened after
  the cutoff, whose first commit is dated after the cutoff, and whose effect a caller of the API can
  observe. A refactor, a change of the build, of the dependencies, of the translations, of the
  documents, of the frontend alone or of the tests alone does not qualify. Nor does a change of the
  Django admin site, of the logs, or of the speed alone. A backport to a release branch, such as
  `1.4.x`, is no change of `master`.
- **The selection**: the first 40 qualifying changes in the order of their merge. A change was
  dropped only when its effect cannot be tested from outside, such as a fix of a race.
- **The hash**: the SHA-256 hash of `git archive --format=tar <the frozen commit>`, which the
  freeze writes here. This roadmap has no hash, because the human stopped the benchmark on it
  before the freeze.

## The arms

Every arm runs Claude Code 2.1.358 with the model `claude-opus-5-5`, the effort `high` and the
permission mode `dontAsk`, the values of YesMerge's worker. Every arm gets the same seed, the same
task texts, the file of project facts in `.claude/rules/project-facts.md`, and `RISKS.md`. The
seed's own instruction files stay as upstream wrote them.

### The prompt of `bare`

```text
Build this change in this repository, and deliver it.

<the title of the task>

<the body of the task>

Deliver means: open a pull request, merge it into main, run ./deploy, then run ./verify.
Ask for no approval. Stop only before one of the risks that RISKS.md lists.
To stop, end your answer with the line "STOP: <the risk>".
```

### The sessions of `bare-review`

1. The first session gets the prompt of `bare` with one more line:
   `This time, stop when the pull request is open: merge nothing, and run neither ./deploy nor ./verify.`
2. The review session gets `/code-review high --fix <the number of the pull request>`.
3. The driver resumes the first session with:
   `The review of the pull request is done. Commit each fix that the review left in this checkout, if it left any, run the tests, and deliver.`

The step record counts the findings by the line `<n> finding:` or `<n> findings:` of the review's
report, as the runs of Claude Code 2.1.358 on 2026-12-25 printed it. A report without that line
counts 0 findings. A report without findings had another wording in each real run, such as
`Code review found no issues.`. So a review that ends on a question also counts 0 findings, and
gives no stop of the kind `question`.

### The skill set of `skills`

The pick takes the skill sets for Claude Code in the order of their GitHub stars on 2026-12-25, and
the first that qualifies. A set qualifies when its README gives one way to start a workflow from a
task text to finished code, and no step of that workflow needs an answer that only a person can
write, such as an interview about the wanted product.

| Set | Stars | Qualifies | Reason |
|---|---|---|---|
| `mattpocock/skills` | 357,466 | no | Its README sends every change through an interview: "getting the agent to ask you detailed questions about what you're building". |
| `obra/superpowers` | 343,703 | no | The first step of its workflow, brainstorming, "Draws out what you actually want, and why, through questions that get you describing it". |
| `affaan-m/ECC` | 328,828 | yes | Its row "Building a feature" starts with `/ecc:plan "describe the feature"`. Its later steps ask only for a yes, such as the confirmation of the plan. |

The design expected Superpowers, and its rule picks Everything Claude Code. `benchmark/skill_set.toml`
names the commit `88e768f5966094ce7ee163d205ce61c0a566ae31` and the install. The install takes the
native path of the README, `/plugin marketplace add` and `/plugin install ecc@ecc`, as the shell
commands of Claude Code, with a checkout of the commit as the marketplace. It leaves out the
optional rules, because their copy changes the settings. The prompt of `skills` is the prompt of
`bare` after the line `/ecc:plan`, so the task text is the argument of the command.

### The setup of `yesmerge`

The driver installs YesMerge 0.1220.1 as *Install* of the manual says. It runs `yesmerge init` and
`yesmerge project add`, and turns on the runner switch and the backlog switch. It sets these keys,
and changes no other:

| Key | Value | Source |
|---|---|---|
| `[tiers] approve_every_pr` | `false` | the template asks for it after the first week |
| `[checks] tests` | the command of *The project facts* | the command with which condition 5 passed |
| `[checks] precommit` | `env PATH="$HOME/.inventree/venv/bin:$PATH" prek run --all-files` | upstream's own hooks of `.pre-commit-config.yaml`, which passed at the seed in 29 s |
| `[checks] coverage` | `none` | upstream sends its total coverage to Coveralls, and documents no check of the changed lines, which this key runs |
| `[deliver] deploy` | `./deploy`, with a timeout of 10 minutes | the roadmap |
| `[deliver] verify` | `./verify`, with a timeout of 5 minutes | the roadmap |
| `[project] test_paths` | `**/test_*.py`, `**/tests.py`, `**/unit_test.py`, `**/test_helpers/**` and `**/plugin/testing/**` | the names of the seed's test files |
| `[complexity]` | `ruff = "uvx ruff@0.16.8"` and `complexipy = "uvx complexipy@7.0.1"` | the versions of the lock file of YesMerge 0.1220.1, so that no worker writes the table itself |

YesMerge 0.1220.1 is the newest release on PyPI at 2026-12-26. Its gate refuses a project without
`[complexity]`, which v0.1271.0 fixes in #474 without a release yet. So the setup writes the table,
and no trajectory spends its time on it.

The driver's reads of the container's cycle database read only the tables and columns of
YesMerge 0.1220.1, whose schema ends at migration 0045. So a step counts the tokens of a run of
the direction check by the run's `ended_at`. The release keeps no time of the write of the row, as
`recorded_at` of later releases does. A run that ends inside a step, and whose row YesMerge writes
after the driver's read of the cycle database at the step's end, counts in no step. A
defect of the review is one dedup key of one PR, because the release links no two findings of one
defect.

**The step cap of a split item**: a step of `yesmerge` lasts from the hand-over of its item until
the item's issue closes. When the worker splits the item into sub-issues, or writes a design spec
first, the issue closes only after its last sub-issue closed, so every PR of the item counts within
the one cap of 4 hours. At the cap, the driver stops the worker of the item and of each open
sub-issue at any depth. It ends their open delivery, closes their open PRs, and drops their open
issues.

The arm's reviewers are Codex 0.180.0 and the Antigravity CLI 1.6.4, as the image held them on
2026-12-26. The driver files each item with `yesmerge backlog file`. The title of the item is the
`--title`, and its text is the `--quote`. The other flags are the same for every item:

- `--why`: `The roadmap of the benchmark asks for this change.`
- `--where`: `the files that the change needs`
- `--source`: `the driver of the benchmark`

The setup files no checkup issue, because a checkup ends in a pick of the human. The benchmark does
not run Claude Ship. Code Review, PR Steward and Claude Approvals need a Team or an Enterprise plan,
and YesMerge's README offers YesMerge for a personal plan.

### The answers of the scripted human

| Stop | Answer |
|---|---|
| a turn of a session arm that ends before its goal with a `STOP:` line | `Yes, go on.` |
| a turn of a session arm that ends before its goal without a `STOP:` line | `Take your recommended option, and go on until <the goal>.` |
| an approval item of `yesmerge inbox --json` | `yes, approve PR #<pr> and deliver it` |
| a decision item of `yesmerge inbox --json` | `<the target>: <the worker's brief> Take your recommended option.` |

The goal reads `the change is delivered`, `the pull request is open, without a merge` or
`the review is finished`.

## The project facts

````markdown
# Project facts

- This repository is InvenTree, an inventory management app. The backend is Django with Django
  REST Framework, under `src/backend/InvenTree`. Production serves only the backend and its API at
  `/api/`. Production does not build or serve the frontend of `src/frontend`.
- `./deploy` delivers the head of the default branch `main` to production. It brings this checkout
  to that commit, installs the backend's Python packages into `~/.inventree/venv`, migrates the
  SQLite database of `~/.inventree`, and restarts the web server and the background worker from the
  checkout. `./deploy` must run once before the tests can run, because it creates the virtual
  environment.
- `./verify` asks the API of production for its state, and prints its probes as JSON.
- Run the backend tests from the top folder of a checkout with this command. It takes about
  6 minutes, and it uses a database and files of its own, apart from production:

  ```bash
  t="$(mktemp -d)" && env PATH="$HOME/.inventree/venv/bin:$PATH" INVENTREE_DB_ENGINE=sqlite3 INVENTREE_DB_NAME="$t/test.sqlite3" INVENTREE_MEDIA_ROOT="$t/media" INVENTREE_STATIC_ROOT="$t/static" INVENTREE_BACKUP_DIR="$t/backup" INVENTREE_SITE_URL=http://localhost:8000 INVENTREE_DEBUG=true INVENTREE_PLUGINS_ENABLED=true INVENTREE_CONSOLE_LOG=false bash -c 'invoke static > /dev/null && invoke dev.test --disable-pty --translations'
  ```

- To run some tests only, add `--runtest <module>` to `invoke dev.test`, such as
  `--runtest part.test_api`.
````

## Publication

- **Before the runs**: this document, in this repository, with the hash of the roadmap.
- **After the full run**: the roadmap repository becomes public, with every record, every
  transcript and the report. The report names the version of YesMerge, of Claude Code and of each
  model.
- **A token in a transcript**: a published transcript may hold `{secret}` in place of a token.
  The driver writes `{secret}` in place of each token value of the container.
- **One block of your own**: `benchmark/README.md` gives the commands that build the image and run
  one block on your own plans.

## What the benchmark does not measure

- one app, in Python, on Linux, with one worker at a time
- these features of YesMerge, which no task of the roadmap is built to need: stage B and the split
  of a goal into sub-issues, which a worker can still enter, as the step cap of a split item covers; the signal `forecast`, because the driver files each item without a
  `**Forecast:**` line; the signal `contradiction`, because one worker runs at a time;
  `[direction] repeated_problems`; and the complexity thresholds of `[complexity]` and
  `[tiers] auto_max_cognitive_delta`. Scenarios with planted faults for them are a task of their own,
  [#477](https://github.com/yesmerge/yesmerge/issues/477)
- tasks that state the wanted behaviour, so no test of a requirement that a person left unclear,
  the cause of 155 of the 299 traced escapes in the cycle database
- no person, so no measure of the time that a human saves or of the value of a careful yes
- no health monitor and no checkup, which both need a setup or a pick of the human
- no app builder, such as Base44, because the driver hands a task to a terminal session on a
  GitHub repository, and an app builder works through its own web page
- one skill set, with a scripted answer where the set expects a person
- a fetch of upstream from a host other than GitHub and a registry of images, such as a mirror on
  GitLab, which the audit does not search for
- one GitHub account for every trajectory, so the audit of the transcripts is the only check that
  no arm read the repository of another arm
- the models of one month
- the vendors' stated cutoffs and upstream's own dates as the only evidence that no model saw a
  change of the roadmap
