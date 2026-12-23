# The checkup that a worker runs on the first backlog issue of a project: design

## Head

### Problem

- `yesmerge doctor --project` lists 8 setup steps of a project. Each step checks the wiring of
  YesMerge, and no step reads the project's tests, structure, documents or tools.
- A worker changes only the files that its issue needs. So a folder without tests stays without
  tests until a task touches it.
- The template `yesmerge.toml` sets `approve_every_pr = true` with the comment "remove this line
  after the first week". The tier-human list of a new project holds only the 11 built-in items. So
  after that week, a change to a risky folder without tests can merge at tier auto.

### Proposal

The checkup reads a project once, after its setup, and offers the human at most eight improvements,
each one future PR.

- The setup files the checkup issue, titled `Checkup of the project`, with the three answers of the
  interview. A worker of the runner takes the issue in the background.
- The worker measures coverage, complexity, the changes per file, the run time and the flaky
  commands.
  It then reads the project along six dimensions: tests, structure, the gap to the standards,
  instruction documents, toolchain and reliability.
- The worker ends with a decision brief. The brief holds at most five quick wins and three long-run
  investments, each with its evidence, its cost, its benefit and its one PR. The interview answers
  rank them.
- The brief also proposes the tier calibration: an own item at `human` for each risky folder without
  tests or without measured coverage. It recommends, with the reason, whether `approve_every_pr`
  stays on.
- The human picks findings and proposals by their ids. Only the picks become backlog issues, as the
  sub-issues of the checkup issue.
- The new command `yesmerge backlog picks` logs each finding with whether the human picked it.

### Architecture

```mermaid
flowchart LR
  S[setup session] -->|yesmerge backlog file| I[checkup issue]
  I --> R[runner pass]
  R -->|prompt with the checkup paragraph| W[worker, skill project-checkup]
  W -->|reads| P[project files, git history, trial result, tool versions online]
  W -->|decision brief| H[the human]
  H -->|yesmerge answer| W
  W -->|yesmerge backlog picks| L[log checkup-picks and a comment on the issue]
  W -->|yesmerge backlog split or file| T[sub-issues of the checkup issue]
```

### New parts

- The skill `project-checkup`: the filing of the checkup issue and the steps of its worker. Quote:
  "A worker runs the checkup in the background." The closest part is the issue body of the weekly
  vendor check, which a worker follows. The checkup's steps also serve the setup session, and its
  body holds the human's answers.
- The log `checkup-picks`: one line per finding, with whether the human picked it. Quote: "The
  checkup logs which findings the human picks". The closest part is the table `ranked_choices`. Its
  rows need a judge's ranked list in `ranked_entries`, and a checkup has no judge.
- The command `yesmerge backlog picks`: writes the log and posts one comment. The closest part is
  `yesmerge challenge choice`, which records one entry of a judge's list.
- The cap of five quick wins and three long-run investments in one brief. Quote: "at most eight
  findings: five quick wins and three long-run investments". No existing threshold caps the length
  of a brief.

### Size

Two tasks, about 115 net source lines, one new module, no new table and no new service.

### Questions

None.

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | The section *Filing the checkup issue* of the skill `project-checkup` gives the one command that files the checkup issue: the title `Checkup of the project`, and the three answers of the interview in `--why`. |
| S2 | The prompt of a worker on an issue titled `Checkup of the project` adds a paragraph. The paragraph sends the worker to the section *The worker of a checkup issue* of the skill, in place of stages B to G. |
| S3 | The worker measures the coverage of each folder, the complexity, the changes per file, the run time of each command and the flaky commands, as section 3.2 says. A fact without a measure says "not measured" and why. |
| S4 | The worker reads the project along six dimensions: tests, structure, the gap to the standards, instruction documents, toolchain and reliability. |
| S5 | Each finding has an id, a title, a dimension, a kind, its evidence, its cost, its benefit and its one PR. The kind is `quick win` or `long run`. |
| S6 | The brief holds at most five quick wins and three long-run investments. The worker checks the cap before it sends the brief. The interview answers rank the findings. |
| S7 | The brief proposes an own item at `human` for each risky folder without tests or whose files no coverage report measures, one proposal per folder. It recommends, with the reason, whether `[tiers] approve_every_pr` stays on. A `none` in `[checks] precommit` or `[checks] coverage` counts toward keeping it on. |
| S8 | No finding proposes a rewrite of old code to the coding standard. The worker ranks hot spots: files with many changes, high complexity and low coverage. |
| S9 | A finding that proposes a new linter starts the linter with a baseline file, or on the changed lines only. |
| S10 | The worker looks up the current version of each tool online. An update is a finding, and a major upgrade is a long-run investment. |
| S11 | The worker ends with a decision brief of the findings and the proposals, and the turn-end line `GATE: decision`. |
| S12 | After the human's answer, the worker runs `yesmerge backlog picks` with the findings file and the picked ids. |
| S13 | `yesmerge backlog picks` refuses an issue that is not open or not titled `Checkup of the project`, a findings file that breaks section 3.6, and a picked id that the file lacks. |
| S14 | `yesmerge backlog picks` writes one INFO line per finding to the log `checkup-picks`, then posts one comment that names the picked and the other findings. |
| S15 | The worker files one task per picked finding, and one task for the accepted proposals of the tier calibration, as sub-issues of the checkup issue. With no task, the worker closes the checkup issue as completed. |

### 2. Parts

| Part | What the design does with it | Why |
|---|---|---|
| worker, the agent run | reuses it to run the checkup | a backlog issue already gets a worker; the checkup needs no new kind of agent run |
| the runner pass | reuses it to start the checkup issue | the checkup issue is a backlog issue |
| `backlog_issue_prompt` of `src/yesmerge/workers/__init__.py` | changes it: adds the checkup paragraph for the checkup title | the paragraph of a production-check issue works the same way |
| the prompt `worker/checkup_issue.md` | adds it | the paragraph is a text that the code picks by a condition, so it gets its own file |
| the skill `project-checkup` | adds it | see *New parts* |
| `yesmerge backlog file` | reuses it to file the checkup issue, and a single task under the checkup issue with `--parent` | it files an issue with a title, a body and a parent |
| `yesmerge backlog split` | reuses it to file two or more tasks under the checkup issue | it files a task block under an open parent, and closes the work item of the parent's branch |
| `yesmerge answer` | reuses it for the human's pick | it already gives a worker the human's answer to a decision brief |
| the trial result `yesmerge-trial.json` | reuses it for the run time and the flaky commands | the readiness trial already ran each command twice |
| `[project] test_paths` | reuses it to tell test files from other files | the key holds the project's test patterns |
| `[tiers.human] own` | reuses it for each proposed own item | the key already holds the project's own items |
| `append_log_line` of `src/yesmerge/store/logs.py` | reuses it for the log `checkup-picks` | it writes one locked JSON line |
| `add_comment` of `src/yesmerge/origins/github.py` | reuses it for the comment of the picks | it posts one comment on an issue |
| `yesmerge backlog picks` and the log `checkup-picks` | add them | see *New parts* |
| the title constant `CHECKUP_TITLE` in `src/yesmerge/domain/backlog.py` | adds it | the prompt and the command both recognize the checkup issue by its title, as the production check recognizes its issue |

### 3. Design

#### 3.1 The checkup issue

The setup session files the issue with this command of the skill's section *Filing the checkup
issue*:

```bash
yesmerge backlog file --title "Checkup of the project" --where "the whole project" \
  --source "the setup of <YYYY-MM-DD>" \
  --why "<the stage of the project>. <what hurts most today>. <the improvement work that the human accepts: none, quick wins, or a steady share>."
```

`backlog_issue_prompt` adds the paragraph of `worker/checkup_issue.md` when the title equals
`CHECKUP_TITLE`. The paragraph reads: "Issue #$number is a checkup issue. Invoke the
`project-checkup` skill, and follow its section *The worker of a checkup issue* in place of stages B
to G."

- **Title, not a label**: The title marks the issue, as `Check the delivery of #` marks a
  production-check issue. A label would be a new part with the same job. The trade-off: an issue
  that the human renames loses its paragraph, and its worker works it as a plain backlog issue.
- **Failure path**: When the filing fails, `yesmerge backlog file` prints the error of `gh`, and the
  setup session files again. The runner starts the issue as any backlog issue while the runner
  switch and the backlog switch of the project are on. Otherwise
  `yesmerge runner launch backlog/<the checkup issue>` starts it. Task T6 of #255, issue #261, adds
  the setup step that asks the interview and runs this command, after the readiness trial passed and
  after the issue of a missing test setup, when the project has one.
- **Two runs at once**: Before the filing, the setup session searches the open issues for the title,
  as *Filing a backlog issue* of the cycle standard says. Two setup sessions at the same moment can
  still file two issues, and the human drops one with `yesmerge backlog drop`.
- **Line frequency**: one checkup issue per project, at its setup, and one decision brief per
  checkup issue.

#### 3.2 The measures

The tool stays blind to the language, so the skill names a measure and its source, and the worker
runs the project's own tools.

- **Coverage**: The worker runs `[checks] tests` once in its worktree, as a long job, and reads the
  coverage of each folder from the report that the command writes, such as `coverage.xml`. A folder
  whose files no report measures has no measured coverage. The run waits for no test slot. The
  trade-off: once per project, the run can share the machine with another full run. A failed run
  is a finding of the dimension tests, and the worker reads the coverage from the report that the
  run still wrote, or marks coverage not measured.
- **Complexity**: the measure of a tool that the project's toolchain already holds, such as
  `[complexity] complexipy` for Python. Without such a tool, complexity is not measured.
- **Changes per file**: the count of commits that change each file, over the whole history of the
  default branch, from `git log --name-only`. The whole history needs no window to choose.
- **Run time and flaky commands**: from the trial result, `$(git rev-parse --git-common-dir)/yesmerge-trial.json`.
  A flaky command passed in one round and failed in the other. The worker reports the command with
  its recorded error, and names a flaky test only when that error names one. A run with `passed`
  null did not run, because an earlier command of its round failed. Such a run has no measured
  time, and the flakiness of its command is not measured. Without the file, both facts are not
  measured, and the brief says to run `yesmerge project trial .` in the project's checkout.
- **Tool versions**: the current version of each tool, from the tool's release page online. A failed
  lookup leaves the version not checked.

#### 3.3 The dimensions and the findings

The skill gives each dimension what the worker reads:

- tests: the coverage, the test files of `[project] test_paths`, and the flaky commands
- structure: the hot spots, the size of modules, and the cycles between folders
- the gap to the standards: the coding standard and the file of `[review] coding_standards`, by hot
  spot, never as a bulk rewrite
- instruction documents: `README`, `CLAUDE.md`, `AGENTS.md` and the list of building blocks, for a
  contradiction or a stale text
- toolchain: the run time of each command, the linters, and the tool versions
- reliability: the logs and the error handling of the risky folders

A risky folder is a folder whose failure in production costs money or data, such as payments, the
writes to a database, sign-in, or deletion. A quick win is a finding whose one PR skips stage B and
matches no item at `human` of the tier-human list, except a major upgrade of a tool. Every other
finding is a long run. The test reuses
the rules of the cycle standard, so the skill sets no size of its own.

The ranking: first the findings on what hurts most, then by the stage of the project. Quick wins come
before long-run investments, unless the human accepts a steady share.

#### 3.4 The tier calibration

The proposals are separate from the findings, and need no place under the cap.

- **Own item**: one proposal per risky folder without tests or without measured coverage, such as a
  folder of SQL migrations or of Terraform files. A folder that meets both conditions gets one
  proposal with both reasons. The proposal gives the words and the paths of
  the own item in `[tiers.human] own`.
- **`approve_every_pr`**: one recommendation, keep on or turn off, with the reason. A `none` in
  `[checks] precommit` or `[checks] coverage`, and each risky folder without tests, count toward
  keeping it on.
- The proposals that the human accepts become one task, whose PR changes `yesmerge.toml`. That PR
  matches item 8 of the tier-human list, so the human approves it at stage F.

#### 3.5 The brief and the pick

1. The worker writes the findings file, as section 3.6 says, into its temporary folder. It checks
   that the file holds at most five quick wins and three long runs.
2. The worker writes the decision brief with the `messages-to-the-human` skill: the findings in
   their rank, each with its id `F<n>`, and the proposals, each with its id `C<n>`. It ends the turn
   with `GATE: decision`.
3. The human answers with the ids that they pick. `yesmerge answer` gives the worker the answer.
4. The worker runs `yesmerge backlog picks <the checkup issue> <the findings file> --picked <ids>`,
   with only the picked ids `F<n>`. When the human picked no finding, `--picked` takes no id. The
   worker keeps the picked ids `C<n>` for the task of the tier calibration. Before the command, the
   worker writes the file again from its brief, into the temporary folder that its system prompt
   names now. The worker after the pick runs as a new job, and Claude Code refuses its write into
   the temporary folder of step 1.
5. The worker files the tasks, as section 3.7 says.

#### 3.6 `yesmerge backlog picks`

The command lives in the new module `src/yesmerge/cli/checkup_picks.py`, and `parser.py` registers
it as the action `picks` of `yesmerge backlog`. Its arguments: the issue number, the path of the
findings file, and `--picked` with zero or more finding ids.

The findings file is YAML:

```yaml
findings:
  - id: F1
    title: Run the flaky test of the queue in isolation
    dimension: tests
    kind: quick win
```

- `id`: `F` and a number, unique in the file.
- `dimension`: one of `tests`, `structure`, `standards gap`, `instruction documents`, `toolchain`,
  `reliability`.
- `kind`: `quick win` or `long run`.

The command takes these steps:

1. Read the findings file into the model `CheckupFindings`, which refuses every other field.
2. Refuse a picked id that the file lacks.
3. Read the issue live. Refuse a closed issue and a title other than `CHECKUP_TITLE`.
4. Write one INFO line per finding to the log `checkup-picks`, with the fields `repo`, `issue`,
   `finding`, `title`, `dimension`, `kind` and `picked`.
5. Post the comment `The picks of the checkup: F2, F5. Not picked: F1, F3, F4.` on the issue.

- **Failure path**: A failed read of the file or of the issue stops the command before any write. A
  failed log write stops the command before the comment, and a rerun writes every line. A failed
  comment leaves the lines written, and a rerun writes them a second time. A reader of the log keeps
  the newest line of each `repo`, `issue` and `finding`.
- **Two runs at once**: One worker holds the branch of the checkup issue, so a second run comes only
  from a session by hand. Each run writes its lines and its comment. The lock of `append_log_line`
  keeps each line whole, and the reader's rule above drops the copies. Before the filing of section
  3.7 starts, the human can change a pick, and a rerun with the new picks follows that rule. After
  the filing started, a rerun repeats the same picks.
- **Line frequency**: at most eight log lines and one comment, once per project.

#### 3.7 Filing the picks

The tasks are the picked findings, plus one task for the accepted proposals of the tier calibration.
Each task's title starts with its ids, such as `F2:` or `C1, C3:`. Before the filing, the worker posts
on the checkup issue one comment with the whole text of each picked finding and each accepted
proposal, so that the worker of each task reads its scope and its evidence on the parent issue.

- **Two or more tasks**: The worker writes a task block of the tasks, and runs
  `yesmerge backlog split <the file> --parent <the checkup issue> --done-when "<each picked finding merged>"`.
  The split closes the worker's work item.
- **One task**: The worker runs `yesmerge backlog file --parent <the checkup issue>`, then
  `yesmerge work close backlog/<the checkup issue> --outcome resolved`.
- **No task**: The worker closes the checkup issue as completed with a comment, then runs
  `yesmerge work close backlog/<the checkup issue> --outcome resolved`.

The checkup issue closes when its last sub-issue closes, as every parent does.

- **Failure path of the split**: When `yesmerge backlog split` fails, the worker runs it again,
  because the split files no task twice.
- **Failure path of the filing**: When `yesmerge backlog file` prints that it filed an issue, the
  worker files no second issue. The worker runs the command that the error names. When the error
  says that the filed issue is no sub-issue, the worker runs
  `gh issue edit <the filed issue> --parent <the checkup issue>`, then
  `gh issue edit <the checkup issue> --remove-label backlog`. The worker closes its work item after
  these commands succeed.

### 4. Size forecast

- T1: 110 net source lines. The new module `src/yesmerge/cli/checkup_picks.py`: 85 lines with its
  docstrings. The action in `src/yesmerge/cli/parser.py`: 18 lines. `CHECKUP_TITLE` and its comment
  in `src/yesmerge/domain/backlog.py`: 2 lines. The log name and its comment: 5 lines.
- T2: 5 net source lines in `src/yesmerge/workers/__init__.py`. The skill and the prompt are
  `.md` files, which count no net source lines.
- New modules: `src/yesmerge/cli/checkup_picks.py`. No new table and no new service.

### 5. Terms

- checkup: the one-time read of a project after its setup, which ends with a list of findings for
  the human.
- checkup issue: the backlog issue titled `Checkup of the project`, on which a worker runs the
  checkup.
- finding: one improvement that the checkup offers, with its evidence, its cost, its benefit and its
  one PR.
- tier calibration: the proposals of own items at `human`, and the recommendation on
  `[tiers] approve_every_pr`.
- findings file: the YAML file of section 3.6, which lists the findings of a brief.
