# YesMerge

**Nothing merges without evidence. The risky changes wait for your yes.**

YesMerge is a free command-line tool and a Claude Code plugin. It runs your coding agents through a
development cycle, from a GitHub issue to a check in production. A safe change merges without you once
its tests, its end-to-end check and its reviews pass. A risky change, such as a schema migration or a
secret, waits for your yes. You decide what is safe and what is risky.

<br>

<h2 align="center"><a href="https://yesmerge.dev">See YesMerge at work on yesmerge.dev →</a></h2>

<p align="center">
  <b><a href="https://yesmerge.dev/#demo">Follow one feature in pictures</a></b>, from your request to production.<br>
  See the plan, the agents at work, and the moments that need your yes.
</p>

<a href="https://yesmerge.dev/#demo">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="website/demo/board-dark.webp">
  <img alt="The Tasks tab of the dashboard. One task waits for your approval, two tasks run at the same time, one comes next, three wait and two are done." src="https://raw.githubusercontent.com/yesmerge/yesmerge/main/website/demo/board-light.webp">
</picture>
</a>

<br>

YesMerge is an alpha: commands and settings still change.

## Highlights

- **You read fewer PRs.** In YesMerge's own repository, 68% of 1,187 PRs merged automatically, by
  [a list of risky changes](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#two-tiers) that you edit.
- **"Done" means it works in production.** A code change passes [your tests](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#evidence),
  [an end-to-end check](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#end-to-end-check) and [a review](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#independent-reviewers) before the
  merge. After the deploy, an agent [checks in production](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#production-check) that it does its job.
- **An error at 3:00, a fix before you wake up.** [The health monitor](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#health-monitor) turns a new
  error in your logs into an issue, and an agent starts to fix it. A risky fix still waits for you.
- **Agents make mistakes. YesMerge catches some of them in code.** [The guard](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#guard) checks each
  command before it runs, and [the gate](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#gate) lets no PR merge without proof.
- **Every step leaves a record, so you can ask.** [A database on your machine](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#local-records) holds
  each test run, finding, approval, deploy and defect. For example, ask how often a merge goes wrong. In
  YesMerge's own repository, 7.8% of 824 reviewed PRs later turned out to bring a defect. Each repair
  [names the PR](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md#escape-tracking) that brought it.

The numbers come from one operator's own projects. [How we counted](https://github.com/yesmerge/yesmerge/blob/main/docs/numbers.md)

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

## Quick start

You need a GitHub repository, a Claude plan such as Pro or Max, and macOS, Linux or Windows. The manual
lists [the programs and the free memory](https://github.com/yesmerge/yesmerge/blob/release/docs/manual.md#before-you-install).

Open Claude Code in the folder of your project, and type this sentence:

> Set up YesMerge for this project as https://github.com/yesmerge/yesmerge/blob/release/docs/setup.md says.

Claude installs what is missing, and asks you what it cannot read from the project. When the project has
no tests yet, the setup files them as the first task. In a new project, every PR waits for your yes
until you remove one line. So you can watch the cycle before you let it merge.

Two other ways to start:

- [Try the sample project](https://github.com/yesmerge/yesmerge/blob/release/docs/manual.md#try-the-sample-project): a small fix merges alone, and a
  schema migration waits for you.
- [Install by hand](https://github.com/yesmerge/yesmerge/blob/release/docs/manual.md#install), step by step.

## What YesMerge does not do

- **It does not run in a cloud.** Your machine must be on, and only one machine per project may start
  agents automatically.
- **It does not replace your CI/CD.** It calls your deploy command, and can wait for your CI jobs. When
  you have no CI/CD yet, ask for it: an agent builds it like any other task.

Agents run commands on your machine and merge code for you. [Read what protects you, and where your
code goes](https://github.com/yesmerge/yesmerge/blob/main/SECURITY.md).

YesMerge works with Claude Code, Codex and the Antigravity CLI. It is not affiliated with Anthropic,
OpenAI, Google or GitHub.

## Documentation

- [yesmerge.dev](https://yesmerge.dev): one example from a request to production, the eight stages of the
  cycle, and the guard and the gate.
- [The features](https://github.com/yesmerge/yesmerge/blob/main/docs/features.md): what each feature does, how it works, what you control and where
  it stops.
- [The setup guide](https://github.com/yesmerge/yesmerge/blob/release/docs/setup.md) and [the manual](https://github.com/yesmerge/yesmerge/blob/release/docs/manual.md): each step, command, setting and
  file.
- [The numbers](https://github.com/yesmerge/yesmerge/blob/main/docs/numbers.md): how we counted.
- For contributors: [how the gate, the guard and an approval decide](https://github.com/yesmerge/yesmerge/blob/main/docs/how-devcycle-decides.md), [the
  building blocks](https://github.com/yesmerge/yesmerge/blob/main/docs/architecture.md) and [the add-on interface](https://github.com/yesmerge/yesmerge/blob/main/docs/addons.md).
- [The changes of each release](https://github.com/yesmerge/yesmerge/blob/main/CHANGELOG.md).

## How the code was written

Agents wrote YesMerge through its own cycle: the design specs, the plans, the code, the tests and
the documents. Reviewers of Claude, Codex and Gemini reviewed each PR, and agents ran the end-to-end
checks and the production checks. The maintainer chose the direction, approved each PR at tier
human, and answers for the code.

## Contact and license

- A bug or a feature request: open an issue at <https://github.com/yesmerge/yesmerge/issues>.
- A question: ask in GitHub Discussions, at <https://github.com/yesmerge/yesmerge/discussions>.
- A security hole: report it in private, as [SECURITY.md](https://github.com/yesmerge/yesmerge/blob/main/SECURITY.md) says.
- Every other matter: write to hello@yesmerge.dev.

YesMerge is licensed under the Apache License, Version 2.0, in [LICENSE](https://github.com/yesmerge/yesmerge/blob/main/LICENSE).
[CONTRIBUTING.md](https://github.com/yesmerge/yesmerge/blob/main/CONTRIBUTING.md) says how to send a change, and [TRADEMARK.md](https://github.com/yesmerge/yesmerge/blob/main/TRADEMARK.md) says
how you may use the name YesMerge.
