# The features of YesMerge

This page explains each feature of YesMerge: what the feature does, why it exists, how it works, what
you control and where it stops. [The README](../README.md) and [yesmerge.dev](https://yesmerge.dev)
give the short tour. [The manual](manual.md) describes each command, setting and file.

Three words name the work. An agent is the one who does a task. A session is the Claude Code
conversation in which an agent works, and which you can open, read and answer. A worker is an agent that
YesMerge starts in the background.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/cycle-dark.svg">
  <img alt="The development cycle as a ring of eight stages. Plan: GitHub issues hold the tasks, and the runner starts an agent for each one. Design: only for an architectural change. Build: one agent, one branch, one worktree, and a guard that stops shortcuts. Test: the tests, the coverage and an end-to-end check, stored for the exact commit. Review: fresh agents of up to three vendors. Merge: a safe PR merges alone, and a risky PR waits for your yes. Deploy: your deploy and your probes, and a failed deploy stops the next merge until an agent closes it. Operate: a check in production, and new errors go back to the plan as issues. A PR can wait for your yes at Design and Merge." src="images/cycle-light.svg">
</picture>

The features stand in the order of the development cycle. Each stage below names its place in the
cycle standard, the document that the agents follow.

| Stage | Features |
|---|---|
| [Plan](#plan) | [Backlog on GitHub](#backlog-on-github), [Runner](#runner), [Usage pacing](#usage-pacing), [Goals and sub-issues](#goals-and-sub-issues), [Project checkup](#project-checkup) |
| [Design](#design) | [Design spec and plan](#design-spec-and-plan), [Direction check](#direction-check) |
| [Build](#build) | [Workers](#workers), [Guard](#guard), [Standards and skills](#standards-and-skills), [Complexity budget](#complexity-budget) |
| [Test](#test) | [Evidence](#evidence), [End-to-end check](#end-to-end-check) |
| [Review](#review) | [Independent reviewers](#independent-reviewers), [Triage of findings](#triage-of-findings) |
| [Merge](#merge) | [Gate](#gate), [Two tiers](#two-tiers), [Yes in your own words](#yes-in-your-own-words), [Hold](#hold) |
| [Deploy](#deploy) | [Delivery](#delivery), [Stop at a broken deploy](#stop-at-a-broken-deploy) |
| [Operate](#operate) | [Production check](#production-check), [Health monitor](#health-monitor), [Escape tracking](#escape-tracking) |
| [In every stage](#in-every-stage) | [Dashboard and inbox](#dashboard-and-inbox), [Notices](#notices), [Supervisor](#supervisor), [Protection against strangers' text](#protection-against-strangers-text), [Private text filter](#private-text-filter), [Identity for the agents](#identity-for-the-agents), [Local records](#local-records), [Add-ons](#add-ons) |

This map shows the parts and where they run:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/system-dark.svg">
  <img alt="The parts of YesMerge. You file issues on GitHub, and type your yes. On your machine, the runner reads the issues that wait and the logs of production, and starts workers. A worker opens PRs, starts the reviewers and calls the command yesmerge. The command stores the evidence in the database, runs the gate, merges on GitHub and deploys to production. The dashboard reads the database and shows what needs you." src="images/system-light.svg">
</picture>

## Plan

The sections *Working a backlog issue*, *Splitting a goal* and *Filing a backlog issue* of the cycle
standard.

### Backlog on GitHub

Each task is a GitHub issue with the label `backlog`.

- **Why**: You, your team and the agents read one list, in a place that you already use.
- **How it works**: An issue says why the task matters and where to look. The line `**After:**` names
  the issues and the PRs that must close first. The line `Not before:` gives the earliest start.
  Agents file what they find outside their own task as new issues.
- **You control**: The label `hold` keeps an issue from starting. The label `human-action` marks a
  step that only you can take, such as a payment. The label `urgent` puts an issue first.
- **Limits**: YesMerge works only with GitHub. It reads no Jira, Linear or GitLab.
- **More**: *[Backlog](manual.md#backlog)* of the manual.

### Runner

The runner is a scheduled job on your machine that starts a worker for each task that waits.

- **Why**: The backlog moves while you do something else, and no session needs you to start it.
- **How it works**: A pass runs every five minutes. The pass resumes each open PR that no session
  holds, and starts one waiting backlog issue. When a launch fails, the pass writes a note that says
  why.
- **You control**: The runner switch and the backlog switch both start off. The daily cap limits the
  new tasks of one day, 30 by default. Without the runner, `yesmerge runner launch` starts one worker.
- **Limits**: Your machine must be on. Only one machine per project may run the
  runner. A launch leaves 3 GB of
  memory free by default, beside the memory that each running worker can still take.
- **More**: *[The runner switch, the backlog switch and the daily
  cap](manual.md#the-runner-switch-the-backlog-switch-and-the-daily-cap)* of the manual.

### Usage pacing

Usage pacing keeps a share of your weekly Claude limit for you.

- **Why**: Without a limit, the workers can spend your week's usage before you open a session.
- **How it works**: The runner reads the used share of the weekly and the five-hour limit before its
  first launch. It starts no worker when the use runs ahead of twice the even pace of the week, or
  reaches the reserve or the five-hour ceiling.
- **You control**: `[usage]` of the machine config sets the reserve, 20% of the remaining week by
  default, the pace and the five-hour ceiling.
- **Limits**: Without a fresh reading, only an answer of Anthropic that the limit is reached still
  stops a launch. This holds when the newest reading is older than `[usage] stale_sample_minutes`, 60
  by default, and after the weekly reset until a new reading comes.
- **More**: *[Usage pacing](manual.md#usage-pacing)* of the manual.

### Goals and sub-issues

A goal is a change that needs two or more PRs. YesMerge splits the goal into sub-issues, one PR each.

- **Why**: Small PRs are easier to review, and one yes can cover all of them.
- **How it works**: An agent writes the tasks and what depends on what. `yesmerge backlog split` files
  them as sub-issues of the goal. A yes on the goal covers the PRs of its sub-issues.
- **You control**: You approve the goal once, or each PR on its own.
- **Limits**: Some items always ask again on the PR, such as a design spec that needs your choice. A
  yes on a goal covers a destructive operation or a secret only when your yes names it. While
  `approve_every_pr` is true, as in a new project, a yes on a goal covers no PR.
- **More**: *[A yes on an issue](manual.md#a-yes-on-an-issue)* of the manual.

### Project checkup

The checkup measures an existing project once, at its setup, and proposes improvements.

- **Why**: Agents work better in a project whose tests are fast and whose risky folders are known.
- **How it works**: A worker reads the tests, the structure, the toolchain and the reliability of the
  project. It proposes at most five quick wins and three larger investments, each with its evidence and
  its cost. The picks become backlog issues.
- **You control**: You pick by id, such as `F1`, or pick nothing.
- **Limits**: The checkup is a proposal of an agent. It changes no code by itself.
- **More**: *[The checkup](manual.md#the-checkup)* of the manual.

## Design

Stage B of the cycle standard. Most tasks skip it: only an architectural change needs a design.

### Design spec and plan

For an architectural change, an agent writes a design spec and a plan before any code.

- **Why**: A wrong design costs least while it is still text.
- **How it works**: The spec starts with a head of at most 500 words: the problem, the proposal, the new
  parts, the size and the open questions. Reviewers read the spec as they read code. After the merge,
  each task of the plan becomes an issue.
- **You control**: You read only the head. The spec waits for you when you agreed on no direction
  before it. It also waits when it holds an open question, a mockup, a change of the agreed
  direction, or a new part that you did not agree to, such as a component or a table.
- **Limits**: The agent decides whether a change is architectural, by the rule of the cycle standard.
- **More**: The skill [writing-design-specs](../plugin/skills/writing-design-specs/SKILL.md).

### Direction check

A fresh agent, the challenger, asks whether a PR solves the problem in the wrong way.

- **Why**: An agent that is stuck keeps patching. The writer of a design is a poor judge of it.
- **How it works**: A measured signal starts the check, such as the third failed fix of one failure, a
  PR of twice its forecast size, or a file that keeps breaking. The challenger reads the PR and answers
  keep or change. The answer change moves the PR to you.
- **You control**: `[direction]` and `[tiers]` of `yesmerge.toml` set the numbers behind the signals.
- **Limits**: A direction that is wrong and trips no signal gets no check.
- **More**: *[The direction check](manual.md#the-direction-check)* of the manual.

## Build

Stages A and C of the cycle standard.

### Workers

Each worker builds one issue on its own branch.

- **Why**: Several tasks run at once, and none touches your checkout or another task.
- **How it works**: Each worker gets a git worktree, made ready by the `[setup]` steps of the project.
  A lease, a database row, lets only one session write to a branch. The worker follows the cycle up to
  the delivery, or stops with a question for you.
- **You control**: You can open the session of a worker, answer it and take over its branch.
- **Limits**: A worker is always Claude Code. Codex and Antigravity review, and can propose
  designs in a direction check.
- **More**: *[Launch notes](manual.md#launch-notes)* of the manual.

### Guard

The guard is a hook that judges each command of an agent before the command runs.

- **Why**: An agent under pressure takes shortcuts, such as `gh pr merge` or a push to the default branch.
- **How it works**: The guard allows, warns or refuses. A warning names the usual route. The agent can
  repeat the command only after it gives a reason, which YesMerge records. Nothing in a session lifts a
  refusal, such as that of `docker volume rm`.
- **You control**: `[guard]` of `yesmerge.toml` names your protected files and your production commands.
  `yesmerge confirmations` lists each warning that an agent overrode, with its reason.
- **Limits**: The guard catches mistakes. It is no security boundary, and it does not stop an agent that
  works around it on purpose. When the guard itself fails, the command runs.
- **More**: *[The guard](manual.md#the-guard)* of the manual.

### Standards and skills

The standards are the written rules of the cycle, of the code and of the texts. The skills hold the
steps of single tasks, such as how to triage a review.

- **Why**: Each session starts with the same rules, so you do not repeat them in prompts.
- **How it works**: The Claude Code plugin puts the standards into each session of the project, and an
  agent loads a skill when a step names it.
- **You control**: The rules of your own project go into its `AGENTS.md` and into the file that
  `[review] coding_standards` names.
- **Limits**: A model can still ignore a written rule. That is why the gate checks records and not
  promises.
- **More**: *[Your own rules](manual.md#your-own-rules)* of the manual.

### Complexity budget

YesMerge measures how much complexity a PR adds.

- **Why**: Agents add code more easily than they remove it.
- **How it works**: A PR over the budget gets one pass that simplifies it. A PR that is still over the
  budget gets a [direction check](#direction-check).
- **You control**: `[tiers] auto_max_cognitive_delta` sets the budget, 30 by default. A project without a
  `[complexity]` table measures nothing.
- **Limits**: The measure reads only Python files.
- **More**: *[Complexity](manual.md#complexity)* of the manual.

## Test

Stage D of the cycle standard.

### Evidence

The evidence is the stored result of each check, tied to one commit of the PR.

- **Why**: "All tests pass" in a chat message proves nothing. A stored result at the last commit does.
- **How it works**: `yesmerge evidence run` runs your linter, your tests and your coverage command
  itself, and stores what they returned. A new commit needs new evidence.
- **You control**: `[checks]` of `yesmerge.toml` names the commands. The gate asks for 80% coverage of the
  changed lines by default. `[checks] ci_jobs` adds GitHub Actions jobs that must be green.
- **Limits**: The evidence is as good as your tests. A project without tests gets little from the gate.
  A PR that only adds, changes or removes `.md` files under `docs/` needs no evidence, unless
  `[checks] tested_documents` names a changed file.
- **More**: *[Evidence](manual.md#evidence)* of the manual.

### End-to-end check

An agent runs the change as a user or a program would, and records what it saw.

- **Why**: Unit tests can pass while the feature does not work.
- **How it works**: The check fits the change: a page opens in a browser, a script runs over real rows,
  a migration runs and its columns are read back. The record also names a neighboring case that must
  stay as it was. The record appears on the PR.
- **You control**: You read the record on the PR. Your project's own rules can add checks.
- **Limits**: The agent writes this record itself. A change that nobody can see at run time, such as a
  type hint, records a skip with a reason.
- **More**: The skill [end-to-end-verification](../plugin/skills/end-to-end-verification/SKILL.md).

## Review

Stage E of the cycle standard.

### Independent reviewers

Reviewers with a fresh context read the PR. They come from up to three vendors.

- **Why**: The writer does not grade its own work, and another vendor's model finds other defects.
- **How it works**: In the first round, Claude and Codex read each PR, and Gemini also reads each PR with
  code. The reviewers do not see each other's findings. A serious accepted finding starts a second round.
- **You control**: `[review.round1]` of `yesmerge.toml` picks the vendors. Codex and Gemini need their
  own command-line tools and plans.
- **Limits**: At [tier auto](#two-tiers), a PR that only adds, changes or removes `.md` files under `docs/`
  gets no review. A design spec and a file of `[checks] tested_documents` still get one. With Claude
  alone, a model reviews its own family. In our own data, three reviewers together named 12 of 41 code
  defects that later escaped.
- **More**: *[Reviews](manual.md#reviews)* of the manual.

### Triage of findings

The worker answers each finding, and does not apply findings blindly.

- **Why**: Some findings are wrong, and some fixes cost more than the defect.
- **How it works**: Each finding passes three questions: is it correct, is it worth a fix, and does the fix
  keep the code simple? The worker replies on the thread with the decision and the reason. A fix that would
  change the design goes to a [direction check](#direction-check).
- **You control**: You read each decision on the PR. An open must-fix thread stops the merge.
- **Limits**: The worker that wrote the code also judges the findings.
- **More**: The skill [independent-review](../plugin/skills/independent-review/SKILL.md).

## Merge

Stage F of the cycle standard, and stage G step 2, deliver the PR.

### Gate

The gate is a list of checks in code. A PR merges only when every check passes.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/gate-dark.svg">
  <img alt="The gate. A PR passes when every check passes, among them: the linter, the tests, the coverage and an end-to-end check at the last commit, the named CI jobs, no open must-fix finding, an answer to each direction check, no hold, no merge conflict, and the probes of the last delivery. A failed check goes back to the agent. A PR at tier auto then merges without you. A PR at tier human waits for your yes. The delivery tests the merged result, merges, deploys and runs the probes." src="images/gate-light.svg">
</picture>

- **Why**: A rule in a prompt is a request. A check in code gives the same answer each time.
- **How it works**: `yesmerge gate check` prints each check with its result and its reason. The checks
  cover the evidence, the CI jobs, the open findings, the direction checks, your yes, the migrations,
  the merge conflicts and the last delivery. A check that cannot read its facts fails.
- **You control**: `yesmerge.toml` sets the limits that the checks read.
- **Limits**: The gate runs on your machine. A person with write access can still merge on GitHub, unless
  a GitHub ruleset stops the merge.
- **More**: [How the gate decides](how-devcycle-decides.md#the-gate).

### Two tiers

Each PR has a tier. A PR at tier auto merges without you. A PR at tier human waits for your yes.

- **Why**: You read the few PRs that can hurt you, and not every PR.
- **How it works**: A list of items decides the tier. The built-in items include UI changes, spending,
  schema migrations, destructive operations, secrets, binary files and changes to the agents' own
  rules. The first line of the PR names the item that matched.
- **You control**: Most items take `human` or `auto`. You can add your own items, such as each change
  under `src/billing/`. A new project starts with `approve_every_pr = true`, so every PR waits for you
  until you remove the line.
- **Limits**: The gate itself finds a protected path, a path of your own items and a binary file. For
  every other item, such as a schema migration or a UI change, it relies on the judgment of the agent.
  Add your migrations folder as an own item, and the gate stops each migration.
- **More**: *[Who approves what](manual.md#who-approves-what)* of the manual.

### Yes in your own words

An agent can record your yes only by quoting a whole message that you typed.

- **Why**: An agent can misread "looks good so far" as an approval.
- **How it works**: You type a message such as "yes, merge #4" in a Claude Code session. The agent quotes
  the message, and YesMerge looks for it in the session's transcript. A message of a background
  session never counts, and neither does a message older than 24 hours.
- **You control**: A yes covers each PR that your message approves, or a goal with its sub-issues.
- **Limits**: YesMerge knows one human per machine. It has no named approvers and no second approver.
  While `approve_every_pr` is true, each PR needs a yes of its own.
- **More**: *[Approvals and holds](manual.md#approvals-and-holds)* of the manual.

### Hold

A hold stops the merge of a PR, or of every PR under an issue.

- **Why**: You need one word that stops work at once, also work that needs no yes.
- **How it works**: You say "hold #4" in a session, and the agent records the hold. The gate then fails at
  both tiers. The delivery reads the hold again right before the merge.
- **You control**: Only a newer yes of yours ends the hold.
- **Limits**: A hold cannot undo a merge.
- **More**: *[Approvals and holds](manual.md#approvals-and-holds)* of the manual.

## Deploy

Stage G of the cycle standard.

### Delivery

`yesmerge deliver` takes a PR from the gate to a checked deploy, one step after another.

- **Why**: A merge is not the end of a change. The change still has to reach production.
- **How it works**: When the default branch moved, the command first runs the linter and the tests on the
  merged result. It then merges, deploys, applies the migrations and runs your probes. A probe is one
  check of production, such as a request to the home page. A rerun goes on at the step that failed.
- **You control**: `[deliver]` of `yesmerge.toml` names your deploy, migrate and verify commands. A step
  without a command passes.
- **Limits**: YesMerge calls your deploy command, and does not replace your CI/CD. Only the machine that
  built a PR can deliver it.
- **More**: *[Deliveries](manual.md#deliveries)* of the manual.

### Stop at a broken deploy

After a merge, no other PR of the project merges until the probes pass or an agent closes the failed delivery.

- **Why**: The cause of a broken deploy is easy to find while only one PR can be the cause.
- **How it works**: The gate of the next PR reads the last delivery, and fails while its probes have not
  passed. An agent then closes the failed delivery with its cause, which lets the PR of the repair merge.
- **You control**: Your probes decide what "works" means.
- **Limits**: Without a verify command no probe runs, so only a failed deploy or migration stops the next
  merge. YesMerge does not roll back a deploy.
- **More**: *[Deliveries](manual.md#deliveries)* of the manual.

## Operate

The last steps of stage G of the cycle standard, and what happens after them.

### Production check

After the deploy, an agent checks in production that the change does what its issue asked for.

- **Why**: Probes show that the service answers. They do not show that this change works.
- **How it works**: The agent looks at the real page, the rows or the log lines, and records what it saw.
  When the change shows only at a later run, such as a nightly job, a new issue checks it after that run.
  When it shows only at an event without a schedule, such as the return of a failure, the agent records
  that the event has not come yet, and no later check follows.
- **You control**: `[guard.production] read_commands` names the commands that may read production.
- **Limits**: The agent writes this record. The check is one look, and no monitoring over time.
- **More**: The skill [production-check-issue](../plugin/skills/production-check-issue/SKILL.md).

### Health monitor

The health monitor reads the logs of your project and files an issue for the new kinds of error.

- **Why**: An error in a log helps nobody until somebody reads it.
- **How it works**: The monitor is a step of the runner's pass. It removes ids, paths and numbers from the
  error lines, so that one error counts as one kind. A worker then repairs the cause through the whole
  cycle.
- **You control**: `[health]` of `yesmerge.toml` names the log files or the commands to read, and the
  levels that count as errors.
- **Limits**: The monitor reads nothing until `[health]` names a log and the runner is on. It runs only while
  your machine is on. It is no replacement for an alerting system.
- **More**: *[The health monitor](manual.md#the-health-monitor)* of the manual.

### Escape tracking

An escape is a defect that a merged PR brought, and that a later PR repaired.

- **Why**: You can trust merges without you only when you know how often they go wrong.
- **How it works**: Each repair PR names the PR that brought the defect, the stage that should have caught
  it and the cause. The gate refuses the PR of a backlog issue with the label `escape` or
  `log-error` without this line. `yesmerge escapes` prints the rate per tier, the causes and the stages.
- **You control**: Compare the rate of tier auto with the rate of tier human. Then read the PRs that
  brought the defects, and decide which items of the tier list to switch.
- **Limits**: YesMerge cannot count a defect that nobody noticed, so the true rate is at least the printed rate.
- **More**: *[Deliveries](manual.md#deliveries)* of the manual.

## In every stage

### Dashboard and inbox

The dashboard shows each task, its state and what waits for you.

- **Why**: With many agents at work, you need one place that says what needs you.
- **How it works**: The dashboard is a page on your own machine, with one row per task. A button opens the
  session or the PR that waits. In Claude Code, the question "what needs me?" gives the same list, and
  `yesmerge inbox --all --tree` prints it in a terminal.
- **You control**: You can start, hold or drop a task from its row.
- **Limits**: Each dashboard shows only its own machine. Some analysis views of the maintainer's own
  setup are not released yet.
- **More**: *[The dashboard](manual.md#the-dashboard)* of the manual.

### Notices

A notice tells you that a task waits for you.

- **Why**: You do not have to watch the agents.
- **How it works**: YesMerge sends one notice per item, and does not repeat it. A notice goes out as a
  desktop banner on macOS and Windows, as a Slack message and as a phone notice through ntfy.
- **You control**: Slack and ntfy start only when you give their addresses.
- **Limits**: You type your yes in a Claude Code session, and not in Slack.
- **More**: *[Notices](manual.md#notices)* of the manual.

### Supervisor

The supervisor finds work that stopped moving.

- **Why**: A headless session can hang or end early, and nobody sees it.
- **How it works**: Each pass gives every branch a state, such as "stuck delivery" or "stalled PR". The
  supervisor restarts or closes what it can, and sends you a notice for the rest. A second check restarts
  the runner itself when its passes stop.
- **You control**: `yesmerge note list` says why a branch did not start.
- **Limits**: The supervisor runs only for a project whose runner switch is on.
- **More**: *[The supervisor](manual.md#the-supervisor)* of the manual.

### Protection against strangers' text

The agents read only the comments of the repository's owner, members and collaborators.

- **Why**: On a public repository, a stranger can write a comment that tells your agent what to do.
- **How it works**: `yesmerge comments` leaves out the text of every other author, and the guard sends
  each other read of comments there. The runner never starts work on a stranger's issue.
- **You control**: You add a collaborator on GitHub.
- **Limits**: The filter covers GitHub. Text from a web page or a package can still reach an agent.
- **More**: *[The commands](architecture.md#the-commands)* of the building blocks.

### Private text filter

The filter keeps secrets and private names out of public issues, PRs and comments.

- **Why**: Agents quote logs and paths, and a public repository shows them to everyone.
- **How it works**: YesMerge posts nothing that holds a token or a webhook address. It writes an alias in
  place of your home folder and of each name that you listed as private.
- **You control**: You keep the list of private names in a file on your machine.
- **Limits**: The filter finds only the secrets whose form it knows and the names that you listed.
- **More**: [The building blocks](architecture.md#where-the-code-stands).

### Identity for the agents

The agents can write on GitHub as a GitHub App, and not in your name.

- **Why**: You and your team can tell your words from the words of an agent.
- **How it works**: You register the App once per owner of repositories. YesMerge then gives each session a
  short-lived token of the App.
- **You control**: The App is optional. Without it, the agents write as you.
- **Limits**: Only you can register the App, in your browser.
- **More**: *[A GitHub App for the agents](manual.md#a-github-app-for-the-agents)* of the manual.

### Local records

YesMerge keeps every fact of the cycle in one SQLite file on your machine.

- **Why**: You can ask why a PR merged, months later, and whether the process works. An example is whether
  the PRs that you approve bring fewer defects than the PRs that merge at tier auto.
- **How it works**: The file holds the evidence, the findings, the approvals, the deliveries and the
  escapes. A daily job backs it up. `yesmerge sql --readonly` runs a query, so you can
  ask an agent the question in plain words.
- **You control**: `yesmerge uninstall --yes` keeps these records. `yesmerge uninstall --yes --purge`
  also removes the database, the logs and the machine config.
- **Limits**: Two machines share no records. The model vendors still get your code from the agents.
- **More**: *[The backup, the logs and the read-only
  query](manual.md#the-backup-the-logs-and-the-read-only-query)* of the manual.

### Add-ons

An add-on is a Python package that adds commands, dashboard tabs and steps of the runner's pass.

- **Why**: You can extend YesMerge without a copy of its code.
- **How it works**: YesMerge finds each installed package that names an entry point in the group
  `yesmerge.addons`.
- **You control**: `yesmerge doctor` lists each add-on, with its version or its load error.
- **Limits**: The interface is experimental. An add-on runs with your full rights.
- **More**: [Write an add-on](addons.md).
