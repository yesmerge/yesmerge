---
name: writing-design-specs
description: >-
  Use at stage B of the development cycle, when you write or review a design spec or its plan, and
  when you write a task block. The skill owns the steps of stage B, the stop for the human at stage
  B, the task block, and the sections and the checklist of both documents.
---

# Writing Design Specs

At stage B, you write two documents, the design spec and the plan.

- The human reads only the head of the design spec. The worker of each task of the plan reads the
  whole design spec and the plan.
- **Design spec file**: Name the design spec `<date>-<topic>-design.md`, with the date as
  `YYYY-MM-DD` and the topic in at most five words joined by dashes, such as
  `2026-10-07-version-at-merge-design.md`. Write the file to the folder that `[project] specs_dir` of
  `yesmerge.toml` names.
- **Plan file**: Name the plan `<date>-<topic>-plan.md`, with the date and the topic of the design
  spec. Write the file to the folder that `[project] plans_dir` of `yesmerge.toml` names. When
  `plans_dir` is unset, set the key first, such as `plans_dir = "docs/plans"`. `yesmerge deliver`
  files the tasks of a plan as issues only when the plan stands in that folder.
- **Code in words**: Describe each change to the code in words, such as the name and the job of a
  new function, in place of source code.

## B. The steps of stage B

1. Write *Problem* of the head.
2. Write the agent part and the plan.
3. Write the other sections of the head from the agent part.
4. When the spec PR's issue holds an agreed direction, compare the head with the agreed direction,
   as *Changed since we agreed* says.
5. Check both documents against *Checklist*. Then commit and push both documents, and open the
   spec PR. Write in the PR body how you reached the design, such as the options that you weighed.
   Add the link of each log that the design spec cites, such as the log of a failed run. Write the
   tier line, and give the spec PR the label of its tier:
   - When item 4 of the tier-human list is at `human`, and the spec PR meets a condition of *The
     stop for the human*, write this tier line:
     `Tier: human — list item 4: "a design spec that meets a condition of the stop for the human at stage B"`.
     Under the tier line, write one line for each condition that the spec PR meets, with the
     condition's number and words, such as
     `Condition 1: "The spec PR's issue holds no agreed direction."`.
   - Otherwise, write the tier line from the diff of the spec PR.
6. Invoke the `independent-review` skill, and run stage E, the independent review, over both
   documents of the spec PR.
   - When a finding's Principle is *Head changes the agreement* or *Agent part and head disagree*,
     run only gate 1 of triage, **Correct?**, on the finding. Fix the finding when gate 1 shows that
     its claim is true.
   - After the fixes of each round, repeat step 4, compare with the agreed direction.
7. After the last round, check the spec PR against each condition of *The stop for the human*
   again. In each command below, write the number of the spec PR in place of `<pr>`.
   - When the tier line names the stop for the human and the spec PR still meets a condition,
     rewrite the condition lines under the tier line.
   - When the tier line names the stop for the human and the spec PR meets no condition, run
     `yesmerge tier promote <pr> --ground scope-reduced --reason "<why no condition holds now>"`.
   - When the spec PR at tier auto meets a condition, and item 4 of the tier-human list is at
     `human`, demote the spec PR. Write into a temporary file the tier line of item 4 of the tier-human list, and one
     condition line per condition that the spec PR meets. Then run
     `yesmerge tier demote <pr> --trigger list-item --reason "$(cat <the file>)"`.
8. When the spec PR is at tier human, or `[tiers] approve_every_pr` of `yesmerge.toml` is true, run
   stage F, the human review, with an approval request. In the approval request:
   - Name each condition of *The stop for the human* that the spec PR meets, and link the section
     of the head that the condition names. For condition 1, "The spec PR's issue holds no agreed
     direction.", link the head.
   - Ask the human to read only the head.
   - When *Questions* holds a question, say that the human's yes accepts the recommended answer of
     each question.

   When a commit after the human's yes changes the head, send a new approval request, and name
   each difference between the two heads.
9. Take the spec PR through stage G, merge and delivery. `yesmerge deliver` files each task of the
   plan as an issue under the parent issue of *The task block*. The runner then starts a worker on
   the branch of each task.

### The stop for the human

While item 4 of the tier-human list is at `human`, the spec PR waits for the human's approval of the
head when the spec PR meets one of these conditions:

1. The spec PR's issue holds no agreed direction.
2. The head has a *Mockup* section.
3. The head has a *Changed since we agreed* section.
4. *New parts* holds the line of an added component, scheduled job, agent run or table, without a
   quote of the agreed direction that names the part or leads to it.
5. *Questions* holds a question.

## The head

Write the head as the first section of the design spec, under the heading `## Head`. Write the head
in these sections and this order, each under a heading of its name.

| Section | Holds |
|---|---|
| **Problem** | what is wrong today, in measured numbers |
| **Proposal** | the goal in one opening sentence, then at most seven bullets of what changes. Put first the bullets of what the human sees, does, pays for or approves, such as a new paid service. |
| **Architecture** | one diagram of the components and how data moves between them, or one sentence that names the components |
| **New parts** | one line per part that the table *Parts* marks as added: its name, its job, the existing part closest to the job, and why that part cannot do the job. One line per existing part that the design reuses in place of a new part that the agreed direction names: its name, and the new part that it replaces. |
| **Size** | one line with the number of tasks, the sum of the net source lines of the tasks, and each new table or service, taken from *Size forecast* of the agent part |
| **Mockup** | what the human sees after the change, only for a change to a GUI, such as a page of the dashboard |
| **Examples** | what the human types, reads or sets, such as a command and its output, a config block or a message to the human, each in a code block. Write *Examples* only when the spec PR meets a condition of *The stop for the human*. |
| **Questions** | each question of the agreed direction, and each other open question that only the human can answer. Give each question your recommendation and your confidence in one word of this list: unlikely, likely, very likely, almost certain |
| **Changed since we agreed** | one line per change, only when the head changes the agreed direction |

- **Own words**: Write the head in your own words. Copy words of the agreed direction only as the
  quotes in *New parts*.
- **Length**: Write the head in 500 words or fewer, without counting the diagram, the mockups and
  the examples. When the head needs more words, give the count and the reason in the PR body and in
  the approval request.
- **Diagram**: In *Architecture*, draw the diagram as a mermaid block when three or more components
  exchange data, or when the design runs three or more steps in a fixed order. Otherwise write the
  sentence.
- **Order of the parts**: In *New parts*, order the lines from the largest kind of part to the
  smallest: a component, a scheduled job or an agent run, then a table, then a command, then a
  config key or a label, then a threshold.
- **Quote**: When words of the agreed direction name a new part or lead to it, quote those words in
  the line of the part. An example is "a weekly report" for a new scheduled job.
- **Mockup file**: Draw each mockup as an SVG file beside the design spec, and embed the file in
  *Mockup*.
- **Other questions**: Answer every other question yourself, and leave the question out of
  *Questions*.

### Changed since we agreed

A change is a place where the head says something other than what the agreed direction says. A
place that only adds a detail that the agreed direction leaves open, such as the name of a column,
is no change. A reuse of an existing part, in place of a new part that the agreed direction names,
is no change.

- **Change with a reason**: Keep each change for which the agent part gives a reason, such as a
  requirement or a part of the code.
- **Change without a reason**: At every other change, make the head match the agreed direction.
- **Change line**: Write one line per change that you keep: the section of the head, what the human
  agreed, what the head says now, and the reason.

## Agent part

Put the agent part after the head, under the heading `## Agent part`. Write the agent part in these
sections and this order.

| Section | Holds |
|---|---|
| 1. **Requirements** | one table with the columns *Id* and *Requirement*, one behaviour per row |
| 2. **Parts** | one table of the parts that the design reuses, replaces, removes or adds, with one row per part: the part, what the design does with the part, and why |
| 3. **Design** | the components and how data moves between them, and each decision with its reason and its trade-off |
| 4. **Size forecast** | the net source lines of each task of the plan, such as −150 for a task that removes code, and each module, table and service that the design adds, such as a new `.py` file or a new server |
| 5. **Terms** | one line per term, in the form `<term>: <definition>` |

- **Requirement id**: Give each requirement an id that starts with `S`, such as `S1`.
- **Design numbers**: Number the subsections of *Design* as 3.1, 3.2 and so on.
- **Failure path**: For each new or changed step that needs something outside the code, such as
  git, a file, the network or another process, say what a failure does.
- **Two runs at once**: For each new or changed step that writes a record, say what happens when
  a second writer writes the record at the same time. The second writer is another run of the step
  or another step. A record is a file, a table row or a GitHub comment, for example.
- **Line frequency**: For each new or changed line for a reader, say how often the code writes the
  line in normal operation, such as once at each deploy. Such a line is a log line, a notice or an
  issue, for example.
- **Forecast count**: Forecast the code lines of each task first. A code line is a line that holds
  code, outside a comment and a docstring. Then run `yesmerge complexity lines` in the worktree, and
  multiply the count by the lines per code line that the command prints. Write the product,
  rounded to a whole number, in *Size forecast*. When the command finds no line of code, count
  each docstring, comment and blank line that a task adds, besides its code lines.
- **Terms of the spec**: Write *Terms* only when two or more sections of the design spec use a term,
  such as the name that the design gives a new table.

## Plan

Write the plan in these sections and this order.

| Section | Holds |
|---|---|
| **Design spec** | the path of the design spec |
| **Task table** | a markdown table with one row per task and the columns *Task*, *Builds*, *Exposes* and *Consumes* |
| **Tasks** | the task block, one fenced `yaml` block under the heading `## Tasks` |
| **Task 1** | the steps of task 1 |

- **Section number**: In the plan, name a section of the agent part by its number and its title,
  such as section 3.2, *Retry*.
- **Instruction**: Write each step as an instruction to the worker of the task.
- **Reason**: Write the reason for a step in the design spec, and not in the plan.
- **Contract**: In the task table, write in *Builds* the sections of the design spec that the task
  builds. Write in *Exposes* and *Consumes* the task's contract: what the task gives the other
  tasks, and what the task takes from them.
- **Task 1**: Make task 1 the smallest task that the other tasks build on and that works on its
  own, from its input to its output. An example is a command that reads one table and prints one
  line.
- **Task 1 only**: Write the steps of task 1 only. The worker of each other task writes the steps
  of its own task from the design spec and the task table.

### The task block

Write the task block in the form that `yesmerge backlog split --help` shows, such as this example
of two tasks:

```yaml
name: forecast-on-the-board
tasks:
  - id: T1
    title: Read each task's forecast from its issue
    start_after: []
    forecast: 40
    where: [src/board/forecast.py, tests/test_forecast.py]
  - id: T2
    title: Show the forecast of each task on the board
    start_after: [T1]
    forecast: 25
    where: [src/board/page.py]
```

- **Start after**: In the `start_after` of each task, name each other task that adds a result that
  this task reads or builds on, such as a new file, a command, a table or a rule. Leave out of
  `start_after` a task whose only link to this task is that both change the same files.
- **Forecast**: Give a task the `forecast` in net source lines that *Size forecast* of the agent
  part gives the task. Leave `forecast` out when the section gives the task no count, or a count
  below zero.
- **Where**: In the `where` of each task, name only the files that the task changes. The runner
  holds the task while an open direction issue names one of these files.
- **Parent**: When the task block names no `parent`, `yesmerge deliver` files the tasks under the
  default parent. The default parent is issue n when the spec PR's branch is `backlog/<n>`, and
  otherwise a new issue titled `Plan <name>`, with the `name` of the task block. When the tasks
  serve the goal of another open issue, such as a goal issue with other tasks of the goal, add
  `parent: <that issue>` below `name`.

## Checklist

Check a design spec or a plan against the rows for every document and the rows for the document's
kind. As a reviewer, check the row *Reinvented part* only when you are the reuse reviewer.

### Rows for every document

| Row | The problem |
|---|---|
| Ambiguity | a requirement that two competent engineers would implement differently |
| Unjustified complexity | a component, a step or an option that the stated problem does not need |
| Missing decision | a question that the document raises and never answers, or an interface that the document changes without saying what depends on the interface |
| Contradiction | two sections of the document that contradict each other |
| Untestable claim | a success criterion that nobody can check |
| Number without data | a threshold, a cap, a window or a count that no measured data named in the document supports, such as a count from the logs or a number of *Problem* of the head |
| Writing standard | a sentence that breaks a rule of the writing standard |
| Reinvented part | a part that an existing part already serves, or an added part whose line of *New parts* lacks the closest existing part or why that part cannot do the job |

### Rows for a design spec

| Row | The problem |
|---|---|
| Missing section | a head or an agent part that lacks a section of its table, other than a section that its own rule leaves out, such as *Mockup* of a change without a GUI |
| Head too long | a head over the word count of the rule **Length**, whose PR body gives no reason |
| Head changes the agreement | a change of the agreed direction in the head that no line of *Changed since we agreed* names, or that a line names only in part |
| Change line without a change | a line of *Changed since we agreed* for a change that the head does not show |
| Change line without a reason | a line of *Changed since we agreed* whose reason names no fact of the agent part, such as a requirement or a part of the code |
| Agent part and head disagree | an agent part or a plan that contradicts the head, or that adds a behaviour that the human sees, does, pays for or approves and that *Proposal* does not state |
| Missing forecast | a *Size forecast* that leaves out the net source lines of a task, or a module, a table or a service that the design adds |
| Missing failure path | a step of the design that breaks the rule **Failure path** |
| Missing two runs at once | a step of the design that breaks the rule **Two runs at once** |
| Missing line frequency | a line of the design that breaks the rule **Line frequency** |

### Rows for a plan

| Row | The problem |
|---|---|
| Missing task table | a plan without the task table, or a task without its *Exposes* or its *Consumes* |
| Missing task block | a plan without the task block |
| Missing task forecast | a task of the task block that breaks the rule **Forecast** |
| Detail outside task 1 | a plan that breaks the rule **Task 1 only** |

## Terms

- design spec: the document of stage B that describes an architectural change and how to build
  the change.
- plan: the list of tasks, one PR each, that builds a design spec.
- spec PR: the PR of stage B that holds the design spec and the plan.
- head: the first section of the design spec, which the human reads and approves.
- agent part: the section of the design spec after the head, which serves the agent that
  implements the change.
- the spec PR's issue: the issue whose work the spec PR does, such as issue n of the branch
  `backlog/<n>`.
- agreed direction: the free text that follows a quote of the human's yes under the heading
  `## The agreed direction`, in the body of the spec PR's issue.
- part: a component, a table, a config key, a label, a scheduled job, an agent run, a command or a
  threshold.
- net source lines: the lines that a change adds to the `.py` files outside the test files, minus
  the lines that the change removes from them. Every line counts, also a docstring, a comment and a
  blank line.
- the reuse reviewer: the run that `--spec-pr` adds to round 1, which asks of each part that a
  design adds whether an existing part serves the job.
- stage: one of the parts A to G of the development cycle, such as stage E, the independent review.
- tier: the label of a PR that says whether the PR merges without the human, at tier auto, or waits
  for the human's yes, at tier human.
- approval request: the message with which an agent asks for the human's yes on a PR that leaves
  the human nothing to choose.
- worker: a headless session that the runner starts on one branch, to build the branch through
  the development cycle.
- the runner: YesMerge's scheduled job that starts one worker per branch that waits for work.
- agent run: a session that a program starts with its own prompt, such as a worker or a reviewer.
