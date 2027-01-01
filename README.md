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

**Use YesMerge when** agents already write much of your code, and reading every PR has become your
bottleneck. It fits a developer or a small team with a project that:

- runs in production and will live for months or years
- has a backlog of many small tasks, such as fixes, upgrades and features

It also fits when you do not trust an agent to follow every rule every time, and still want it to work
without you. YesMerge checks the important rules in code: the guard stops a wrong command, and the gate
stops a merge without proof.

**Skip YesMerge when** one of these holds:

- You build a prototype or a script that you throw away. Claude Code alone is faster.
- You have little experience with software, and want an app without thinking about its code. A
  vibe-coding tool fits you better, because YesMerge asks you to judge risky changes.
- A person must check every change, because a regulator asks for it or because one mistake costs too
  much. You would lose the main advantage of YesMerge: the work that needs nobody.
- You have no Claude plan, your code is not on GitHub, or your code may not go to Anthropic.

## The cycle

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/cycle-dark.svg">
  <img alt="The development cycle as a ring of eight stages. Plan: GitHub issues hold the tasks, and the runner starts an agent for each one. Design: only for an architectural change. Build: one agent, one branch, one worktree, and a guard that stops shortcuts. Test: the tests, the coverage and an end-to-end check, stored for the exact commit. Review: fresh agents of up to three vendors. Merge: a safe PR merges alone, and a risky PR waits for your yes. Deploy: your deploy and your probes, and the next merge waits for them. Operate: a check in production, and new errors go back to the plan as issues. Design and Merge can wait for your yes." src="https://raw.githubusercontent.com/yesmerge/yesmerge/main/docs/images/cycle-light.svg">
</picture>

| What you get | How it works |
|---|---|
| **Work goes on without you** | [The runner](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#runner) starts an agent in the background for each issue that waits. It keeps a share of [your weekly limit](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#usage-pacing) for you. |
| **"Done" means checked** | YesMerge runs your tests itself, and stores [the evidence](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#evidence) for the exact commit. An agent also [runs the change](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#end-to-end-check) as a user would. |
| **A second pair of eyes** | [Reviewers](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#independent-reviewers) of Claude, Codex and Gemini read the PR with a fresh context. Codex and Gemini are optional. |
| **You read only the risky PRs** | [Two tiers](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#two-tiers) split the PRs by a list that you edit. A PR at tier auto merges without you, and a PR at tier human waits for your yes. An agent can record your yes only by quoting [a whole message that you typed](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#yes-in-your-own-words). |
| **Help for an agent that is stuck** | A signal, such as the third failed fix, starts [a fresh agent](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#direction-check) that asks whether the approach is wrong. |
| **A deploy that stops the line** | The next PR merges only after [the probes](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#stop-at-a-broken-deploy) of the last one pass, or after an agent closes the failed delivery. A probe is one check of production that your own command runs. |
| **A check that the change works** | After the deploy, an agent [looks in production](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#production-check) at whether the change does what its issue asked for. |
| **Errors that get fixed** | [The health monitor](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#health-monitor) reads your logs every five minutes, and files an issue for each new kind of error. An agent starts to fix it, also at night. |
| **An honest count of the defects** | An escape is a defect that a merged PR brought, and that a later PR repaired. Each repair names the PR that brought it. So YesMerge prints its own [escape rate](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#escape-tracking), the share of PRs that brought one. |

[The feature reference](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md) explains each
feature, what you control and where it stops.

## The gate

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/gate-dark.svg">
  <img alt="The gate. A PR passes when every check passes, among them: the linter, the tests, the coverage and an end-to-end check at the last commit, the named CI jobs, no open must-fix finding, an answer to each direction check, no hold, no merge conflict, and the probes of the last delivery. A failed check goes back to the agent. A PR at tier auto then merges without you. A PR at tier human waits for your yes. The delivery tests the merged result, merges, deploys and runs the probes." src="https://raw.githubusercontent.com/yesmerge/yesmerge/main/docs/images/gate-light.svg">
</picture>

The gate is code, and not a rule in a prompt. In a new project, every PR waits for your yes until you
remove one line of `yesmerge.toml`. So you can watch the cycle before you let it merge.

## How it compares

Most parts of YesMerge exist somewhere else, and some tools do a part better. YesMerge joins the
parts into one cycle that ends in production and counts its own mistakes.

[The comparison on the website](https://yesmerge.dev/#compare) goes through 13 points for each tool,
with its sources and its date.

## Quick start

| Platform | The scheduled jobs run under |
|---|---|
| macOS | launchd |
| Linux | systemd |
| WSL2 | systemd |
| native Windows | the Task Scheduler |

macOS has the most use so far. The tests of a whole cycle on real Linux and Windows machines are
still under way.

*Before you install* of [the
manual](https://github.com/yesmerge/yesmerge/blob/release/docs/manual.md#before-you-install) lists the
programs, the accounts and the free memory that YesMerge needs.

To set up YesMerge for your own project, open Claude Code in the project's folder, and type this
sentence. Claude installs what the machine lacks, and asks you only what it cannot read from
the project:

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
  nobody noticed yet is no escape, so the true rate is at least 7.8%. The health monitor found 17 of
  these 64 escapes in the logs. Agents found at least 16 more while they tested, reviewed or checked
  other work.
- 37 errors from the logs of the operator's three projects, up to 2027-01-01, got a fix in the code
  with no human approval. The median time from the first log line to production was 36 minutes. Of the
  11 errors that came between midnight and 6:00, 10 were fixed within an hour. A further 48 merged
  fixes mostly lowered the log level of a false alarm, and do not count here.
- On code, a blind judge accepted 82% to 98% of the reviewers' findings, across three reviewer
  models and two judges, on 35 PRs.
- The three reviewers together named 12 of 41 code escapes. So YesMerge does not rely on the review
  alone: the tests, the end-to-end check, the production check and the health monitor each look too.

## Safety and limits

- **Agents act on your behalf.** Agents run commands on your machine, push branches and merge code.
- **The guard is no security boundary.** The guard protects against a mistake of an agent. It does
  not stop an agent that works around it on purpose.
- **You answer for what the agents do.** That covers each command they run and each change they
  merge.
- **Your code goes to the agents' vendors.** The agents that build and review send your code to their
  vendors: Anthropic, OpenAI or Google.
- **No usage data goes to the maintainer.** YesMerge sends no telemetry.

Four more limits hold today:

- The yes on a risky PR is the yes of the developer at that machine. The tool knows no named
  approvers and no second approver.
- Only one machine may run the runner.
- Only the machine that built a PR can deliver it.
- Each dashboard shows only its own machine.

YesMerge does not replace CI/CD. It runs your deploy command, and can wait for your CI jobs.

YesMerge works with Claude Code, Codex and the Antigravity CLI. It is not affiliated with Anthropic,
OpenAI, Google or GitHub.

Some analysis views of the maintainer's own setup are not released yet.

## How the code was written

Agents wrote YesMerge through its own cycle: the design specs, the plans, the code, the tests and
the documents. Reviewers of Claude, Codex and Gemini reviewed each PR, and agents ran the end-to-end
checks and the production checks. The maintainer chose the direction, approved each PR at tier
human, and answers for the code.

## Documentation

- [yesmerge.dev](https://yesmerge.dev): the cycle as an interactive diagram, and the full comparison.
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
