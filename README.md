# YesMerge

**Nothing merges without evidence. The risky changes wait for your yes.**

YesMerge is a free command-line tool and a Claude Code plugin. It runs your coding agents through a
development cycle, from a GitHub issue to a checked delivery in production. A safe change merges
without you once its tests, its end-to-end check and its reviews pass. A risky change, such as a
schema migration or a secret, waits for your yes. You decide what is safe and what is risky. When
your logs show a new error, an agent starts to fix it through the same cycle.

<img alt="A terminal recording of 20 seconds. The gate fails a PR with a schema migration, because it finds no yes. The command yesmerge approve records the yes, and the gate then passes. The command yesmerge deliver merges the PR." src="https://raw.githubusercontent.com/yesmerge/yesmerge/main/docs/images/gate-recording.gif">

The recording is a real run on the sample project. In your project, you type the yes into a Claude Code
session, and the agent records it and delivers the PR.

[The website](https://yesmerge.dev) shows the cycle as an interactive diagram. YesMerge is an alpha:
commands and settings still change.

## Is it for you?

**Use it when:**

- You are a developer, alone or in a small team, and Claude Code already writes much of your code.
- The project runs in production and will live for months or years.
- You have a backlog of many small tasks, such as fixes, upgrades and features.
- Reading every PR has become your bottleneck.

**Skip it when:**

- You build a prototype, a weekend project or a script that you throw away. Claude Code alone is faster.
- You have little experience with software, and want an app without thinking about its code. A
  vibe-coding tool fits you better, because YesMerge asks you to judge risky changes.
- A person must check every change, because a regulator asks for it or because one mistake costs too
  much. YesMerge can wait for your yes on every PR, but then you lose its main advantage: the work that
  needs nobody.
- You have no Claude plan, your code is not on GitHub, or your code may not go to an AI vendor such as
  Anthropic.

## The cycle

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/cycle-dark.svg">
  <img alt="The development cycle as a ring of eight stages. Plan: GitHub issues hold the tasks, and the runner starts an agent for each one. Design: only for an architectural change. Build: one agent, one branch, one worktree, and a guard that stops shortcuts. Test: the tests, the coverage and an end-to-end check, stored for the exact commit. Review: fresh agents of up to three vendors. Merge: a safe PR merges alone, and a risky PR waits for your yes. Deploy: your deploy and your probes, and a failed deploy stops the next merge until an agent closes it. Operate: a check in production, and new errors go back to the plan as issues. A PR can wait for your yes at Design and Merge." src="https://raw.githubusercontent.com/yesmerge/yesmerge/main/docs/images/cycle-light.svg">
</picture>

| What you get | How it works |
|---|---|
| **Work goes on without you** | [The runner](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#runner) starts an agent in the background for each issue that waits. It keeps a share of [your weekly limit](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#usage-pacing) for you. |
| **"Done" means it works in production** | YesMerge runs your tests itself, and stores [the evidence](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#evidence) for the exact commit. An agent also [runs the change](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#end-to-end-check) as a user would. After the deploy, an agent [checks in production](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#production-check) that the change does its job. |
| **A second pair of eyes** | [Reviewers](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#independent-reviewers) of Claude, Codex and Gemini read the PR with a fresh context. Codex and Gemini are optional. |
| **You read fewer PRs** | [Two tiers](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#two-tiers) split the PRs by a list that you edit. A PR at tier auto merges without you, and a PR at tier human waits for your yes. An agent can record your yes only by quoting [a whole message that you typed](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#yes-in-your-own-words). |
| **Help for an agent that is stuck** | A signal, such as the third failed fix, starts [a fresh agent](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#direction-check) that asks whether the approach is wrong. |
| **A deploy that stops the line** | The next PR merges only after [the probes](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#stop-at-a-broken-deploy) of the last one pass, or after an agent closes the failed delivery. A probe is one check of production that your own command runs. |
| **An error at 3:00, a fix before you wake up** | [The health monitor](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#health-monitor) reads your logs every five minutes, and files an issue for the new kinds of error. An agent starts to fix it. A risky fix still waits for you. |
| **You know how often it fails** | An escape is a defect that a merged PR brought, and that a later PR repaired. Each repair names the PR that brought it. So YesMerge prints its own [escape rate](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#escape-tracking), the share of PRs that brought one. |
| **Every step leaves a record, so you can ask** | YesMerge writes each test run, finding, approval, deploy and escape into [a database on your machine](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#local-records). So an agent can answer from your own numbers, such as whether the PRs that you approve bring fewer defects. |

[The feature reference](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md) explains each
feature, what you control and where it stops.

## Agents make mistakes. YesMerge catches some of them in code.

A rule in a prompt is only a request: an agent follows it most of the time, and not every time. So
YesMerge checks the important rules that it can verify in code, at two points: before a command runs,
and before a PR merges.

- **[The guard](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#guard) blocks a command that
  nothing can undo**, such as `docker volume rm`. Only you can run it.
- **The guard warns about a risky command, and names the right way.** For `gh pr merge`, the right way is
  `yesmerge deliver`. The agent takes it, or gives a reason, which YesMerge records. With a reason, the
  command runs once.
- **[The gate](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#gate) lets no PR merge without
  proof.** It reads the stored results for the last commit, and one failed check stops the merge.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/gate-dark.svg">
  <img alt="The gate. A PR passes when every check passes, among them: the linter, the tests, the coverage and an end-to-end check at the last commit, the named CI jobs, no open must-fix finding, an answer to each direction check, no hold, no merge conflict, and the probes of the last delivery. A failed check goes back to the agent. A PR at tier auto then merges without you. A PR at tier human waits for your yes. The delivery tests the merged result, merges, deploys and runs the probes." src="https://raw.githubusercontent.com/yesmerge/yesmerge/main/docs/images/gate-light.svg">
</picture>

In a new project, every PR waits for your yes until you
remove one line of `yesmerge.toml`. So you can watch the cycle before you let it merge.

## Quick start

| Platform | The scheduled jobs run under |
|---|---|
| macOS | launchd |
| Linux | systemd |
| WSL2 | systemd |
| native Windows | the Task Scheduler |

*Before you install* of [the
manual](https://github.com/yesmerge/yesmerge/blob/release/docs/manual.md#before-you-install) lists the
programs, the accounts and the free memory that YesMerge needs.

To set up YesMerge for your own project, open Claude Code in the project's folder, and type this
sentence. Claude installs what the machine lacks, and asks you only what it cannot read from
the project. When the project has no tests yet, the setup files them as the first task:

> Set up YesMerge for this project as https://github.com/yesmerge/yesmerge/blob/release/docs/setup.md says.

To set up the machine by hand, take the steps of *Install* of [the
manual](https://github.com/yesmerge/yesmerge/blob/release/docs/manual.md#install).

Try one pass of the cycle on the sample project, a small task list on SQLite. A small fix merges
alone with its evidence, and a schema migration waits for your yes. The sample needs none of the
scheduled jobs. It runs while `yesmerge doctor` warns, except when the doctor warns that
`~/.config/yesmerge/worker.env` holds no `CLAUDE_CODE_OAUTH_TOKEN`:

```bash
yesmerge sample create ~/tasklist
cd ~/tasklist
gh repo create tasklist --private --source . --push
yesmerge project add .
yesmerge sample issues                 # files two issues, and prints their numbers, such as #1 and #2
claude                                 # accept the trust prompt of ~/tasklist, then type /exit
yesmerge runner launch backlog/1       # the number of the first issue
yesmerge runner launch backlog/2       # the number of the second issue
yesmerge board                         # shows the PR that waits for you
```

When a launch prints `throttled` and the free memory, run it again after the first agent ends. When
no agent runs yet, close other programs, or lower the limit as [the
manual](https://github.com/yesmerge/yesmerge/blob/release/docs/manual.md#the-memory-of-a-launch) says. Read the
waiting PR, run `claude` in `~/tasklist`, and type your yes with the number of the PR, such as
"yes, merge #4".

When you are done, delete the repository with `gh auth refresh -s delete_repo` and then
`gh repo delete tasklist`. Run `yesmerge uninstall` to see what
YesMerge wrote on your machine, then `yesmerge uninstall --yes` and `uv tool uninstall yesmerge` to
remove it. *Try the sample project* of [the
manual](https://github.com/yesmerge/yesmerge/blob/release/docs/manual.md#try-the-sample-project) gives each step in full.

## The numbers

A snapshot of 2026-12-11, except where a line names another date. One operator ran the tool on their
own projects. No team and no outside project took part.

- 1,187 PRs of YesMerge's own repository merged through the gate from 2026-09-27 to 2026-12-10.
- 810 of them, 68%, merged at tier auto, without the operator's yes.
- 64 of 824 reviewed PRs merged before 2026-11-13 later brought an escape, 7.8%. A defect that
  nobody noticed yet is no escape, so the true rate is at least 7.8%. YesMerge itself found at least
  33 of these 64 escapes. The health monitor found 17 in the logs, and agents found 16 while they
  tested, reviewed or checked other work. The record of the other 31 names an audit, a session with
  the operator or no source.
- 37 errors from the logs of the operator's three projects, up to 2027-01-01, got a fix in the code
  with no human approval. The median time from the first log line to production was 36 minutes. Of the
  11 errors that came between midnight and 6:00, 10 were fixed within an hour. A further 48 merged
  fixes mostly lowered the log level of a false alarm, and do not count here.
- PRs with the operator's yes brought an escape more often than the others: 38 of 353, 10.8%, against 69
  of 931 PRs that merged at tier auto, 7.4%. They merged from 2026-09-27 to 2026-12-17, and the records
  were read on 2027-01-01. The operator gets the larger and riskier PRs, so the two groups differ. Without
  the 36 PRs that add more than 50 to the cognitive complexity, the rates are 24 of 332, 7.2%, and 64 of
  916, 7.0%. Of those 36 PRs, 19 brought an escape. PRs that merged on a yes for their issue do not count
  here.
- The guard gave 685 warnings in the operator's projects from 2026-10-05 to 2027-01-01. In 593 of these
  cases, the agent did not repeat the command. Most of the warnings, 442, concerned one rule, on how an
  agent reads the comments of an issue or a PR.
- On code, a blind judge accepted 82% to 98% of the reviewers' findings, across three reviewer
  models and two judges, on 35 PRs.
- The three reviewers together named 12 of 41 code escapes. So YesMerge does not rely on the review
  alone: the tests, the end-to-end check, the production check and the health monitor each look too.

## What YesMerge does not do

- **It does not run in a cloud.** Your machine must be on, and only one machine per project may start
  agents automatically.
- **It does not replace your CI/CD.** It calls your deploy command, and can wait for your CI jobs. When
  you have no CI/CD yet, ask for it: an agent builds it like any other task.

Agents run commands on your machine and merge code for you. [Read what protects you, and where your
code goes](https://github.com/yesmerge/yesmerge/blob/main/SECURITY.md).

YesMerge works with Claude Code, Codex and the Antigravity CLI. It is not affiliated with Anthropic,
OpenAI, Google or GitHub.

Some analysis views of the maintainer's own setup are not released yet.

## How the code was written

Agents wrote YesMerge through its own cycle: the design specs, the plans, the code, the tests and
the documents. Reviewers of Claude, Codex and Gemini reviewed each PR, and agents ran the end-to-end
checks and the production checks. The maintainer chose the direction, approved each PR at tier
human, and answers for the code.

## Documentation

- [yesmerge.dev](https://yesmerge.dev): a demo of one feature from the request to production, and the cycle as an interactive diagram.
- [The features](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md): what each feature does, how it works, what
  you control and where it stops.
- [The setup guide](https://github.com/yesmerge/yesmerge/blob/release/docs/setup.md): the order of the setup steps, who takes each
  step, and the questions of the setup.
- [The manual](https://github.com/yesmerge/yesmerge/blob/release/docs/manual.md): each command, setting and file.
- [How the gate, the guard and an approval decide](https://github.com/yesmerge/yesmerge/blob/main/docs/how-devcycle-decides.md): the code behind
  each decision.
- [The building blocks](https://github.com/yesmerge/yesmerge/blob/main/docs/architecture.md): the parts of the tool and where their code stands.
- [The add-on interface](https://github.com/yesmerge/yesmerge/blob/main/docs/addons.md): how an add-on extends the dashboard, the commands and
  the runner.
- [The changes of each release](https://github.com/yesmerge/yesmerge/blob/main/CHANGELOG.md).

## Contact and license

- A bug or a feature request: open an issue at <https://github.com/yesmerge/yesmerge/issues>.
- A question: ask in GitHub Discussions, at <https://github.com/yesmerge/yesmerge/discussions>.
- A security hole: report it in private, as [SECURITY.md](https://github.com/yesmerge/yesmerge/blob/main/SECURITY.md) says.
- Every other matter: write to hello@yesmerge.dev.

YesMerge is licensed under the Apache License, Version 2.0, in [LICENSE](https://github.com/yesmerge/yesmerge/blob/main/LICENSE).
[CONTRIBUTING.md](https://github.com/yesmerge/yesmerge/blob/main/CONTRIBUTING.md) says how to send a change, and [TRADEMARK.md](https://github.com/yesmerge/yesmerge/blob/main/TRADEMARK.md) says
how you may use the name YesMerge.
