# YesMerge

**Nothing merges without evidence. The risky changes wait for your yes.**

YesMerge is a free command-line tool and a Claude Code plugin. It runs your coding agents through a
development cycle, from a GitHub issue to a checked delivery in production. A safe change merges
without you once its tests, its end-to-end check and its reviews pass. A risky change, such as a
schema migration or a secret, waits for your yes.

<img alt="A terminal recording of 20 seconds. The gate fails a PR with a schema migration, because it finds no yes. The command yesmerge approve records the yes, and the gate then passes. The command yesmerge deliver merges the PR." src="https://raw.githubusercontent.com/yesmerge/yesmerge/main/docs/images/gate-recording.gif">

The recording is a real run on the sample project of the section *Quick start*, with the waits cut and
the name of the test account replaced. An agent played the developer, and typed the yes into a Claude
Code session before the recording. In your project, you type the yes into a session, and the session
then records it and delivers the PR.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/cycle-dark.svg">
  <img alt="The cycle: an issue, a worker builds the branch, the evidence, the review by Claude, Codex and Gemini, the gate, the delivery and the production check. A defect found later goes back as an issue, and its repair names the PR that brought it." src="https://raw.githubusercontent.com/yesmerge/yesmerge/main/docs/images/cycle-light.svg">
</picture>

## How it works

Each task is a GitHub issue. The runner, a scheduled job on your machine, starts a worker for the
issue. A worker is a headless Claude Code session that builds one issue on its own branch and opens
a PR. The worker records the evidence: the project's tests, the coverage of the changed lines and an
end-to-end check of the change. Reviewers of up to three vendors then read the PR.
`yesmerge deliver` merges the PR through the gate, deploys it and runs your probes. A probe is one
check that your `[deliver] verify` command runs against production after a deploy. Last, an agent
checks in production that the change does what its issue asked for.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/system-dark.svg">
  <img alt="The map: on your machine, the runner starts workers, the workers call reviewers, and the yesmerge command records the evidence, runs the gate and delivers. A SQLite database, a dashboard and a health monitor sit beside it. GitHub holds the issues and the PRs, and production gets the deploy and the probes." src="https://raw.githubusercontent.com/yesmerge/yesmerge/main/docs/images/system-light.svg">
</picture>

A guard, a hook in every session, stops an agent that takes a shortcut, such as `gh pr merge` or a
push to the default branch. One SQLite file on your machine holds every fact of the cycle. GitHub
holds the work.

## The gate and its two tiers

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/gate-dark.svg">
  <img alt="The gate: a PR passes when its evidence, its reviews, its direction checks and the last delivery are in order. A PR at tier auto then merges without you. A PR at tier human waits for your yes." src="https://raw.githubusercontent.com/yesmerge/yesmerge/main/docs/images/gate-light.svg">
</picture>

Every PR has a tier. A PR at tier auto merges without you when every check of the gate passes. A PR
at tier human waits for your yes. The tier-human list decides the tier: a schema migration, a
secret, a destructive operation and a change to the agents' instructions are on it, among others.
You can switch most items to `auto`, and add your own items, such as a path like `src/billing/`.

Your yes is a message that you type in a Claude Code session, such as "yes, merge #4". The tool
records a yes only when the recorded quote equals a whole message of yours.

## For one developer

One developer gets the process of a whole team.

- **A backlog that works while you sleep.** The runner starts a worker on each issue that waits.
- **A merge without you, with evidence.** A PR at tier auto merges only with its tests, its
  end-to-end check and its reviews at its last commit.
- **One yes for a whole goal.** A yes on a parent issue covers the PRs of its sub-issues. A few
  kinds of risk, such as a design spec, always ask again.
- **An honest count of the bugs.** An escape is a defect that a merged PR brought, and that a
  later PR repaired. Each repair PR names the PR that brought the defect, the stage that should
  have caught it and the cause. So the tool prints its own escape rate.
- **A second opinion when an agent is stuck.** A measured signal, such as the third failed fix,
  starts a fresh agent that asks whether the direction of the PR is wrong.
- **A stop at a broken deploy.** The next PR merges only after the probes of the last delivery
  passed in production.
- **Bugs that file themselves.** The health monitor reads your project's logs, files an issue for
  each new kind of error, and a worker repairs it.
- **No team plan.** The tool runs on your machine, with your own Claude plan.

A check of the closest tools on 2026-12-14 found four of these in no other tool. The four are the
escape rate, the yes that must quote your own message, the second opinion and the stop at a broken
deploy. A README can leave out a feature, so the check proves no absence.

## Using it in a team

Each developer installs YesMerge on their own machine, with their own Claude plan, and works on the
same repository. The team shares the rules at once, because the rules are files of the repository:
`yesmerge.toml`, `AGENTS.md` and the project's own instruction files.

- **Evidence, and not only an opinion.** A review says that the code looks right. The gate also asks
  for the tests, the coverage of the changed lines and an end-to-end check, all at the PR's last
  commit. Just before the merge, the tool runs the tests again on the PR merged with the newest
  default branch.
- **Reviewers of three vendors.** Claude, Codex and Gemini review a PR independently. In a
  benchmark of the tool's own PRs, a Codex run added more serious defects to a Claude run than a
  second Claude run did.
- **A check of the change in production.** CI/CD shows that the deploy worked. YesMerge also checks
  that this change works.

YesMerge does not replace CI/CD:

| The question | Who answers it |
|---|---|
| Do the tests pass? | CI. YesMerge also runs them itself, because it reads no CI result. |
| Did the deploy succeed, and does the service answer? | CD. YesMerge runs your probes after each deploy. |
| Does this PR's change do in production what its issue asked for? | YesMerge. An agent looks at the real page, rows or log lines, and records what it saw. |
| May the next PR merge? | YesMerge holds it until the probes of the last delivery pass. |

Four limits hold today:

- The yes on a risky PR is the yes of the developer at that machine. The tool knows no named
  approvers and no second approver.
- Only one machine may run the runner.
- Only the machine that built a PR can deliver it.
- Each dashboard shows only its own machine.

## Quick start

| Platform | The scheduled jobs run under |
|---|---|
| macOS | launchd |
| Linux | systemd |
| WSL2 | systemd |
| native Windows | the Task Scheduler |

macOS has the most use so far. The tests of a whole cycle on real Linux and Windows machines are
still under way.

| You need | Why |
|---|---|
| Claude Code, signed in to a Claude plan such as Pro or Max | every worker and every Claude reviewer is a Claude Code session |
| `git`, such as from `sudo apt install git` or `brew install git` | the branches and the commits |
| The GitHub CLI `gh` 2.94.0 or newer | the PRs, the issues and the merge; the `gh` of Ubuntu's own package archive is older, so install `gh` as its page for [Linux](https://github.com/cli/cli/blob/trunk/docs/install_linux.md), [macOS](https://github.com/cli/cli/blob/trunk/docs/install_macos.md) or [Windows](https://github.com/cli/cli/blob/trunk/docs/install_windows.md) says |
| A GitHub repository for each project | the gate merges on GitHub |
| [uv](https://docs.astral.sh/uv/getting-started/installation/) 0.9.17 or newer | it installs YesMerge, and Python 3.14 when the machine has none |
| 3 GB of free memory, and up to 1.5 GB more for each worker that already runs | the runner starts no worker below it |
| Optional: the Codex CLI `codex` and the Antigravity CLI `agy`, each signed in | a reviewer of a second and a third vendor |

To set up YesMerge for your own project, open Claude Code in the project's folder, and type this
sentence. The session installs what the machine lacks, and asks you only what it cannot read from
the project:

> Set up YesMerge for this project as https://github.com/yesmerge/yesmerge/blob/main/docs/setup.md says.

To set up the machine by hand and try the sample project, take the steps below.

Give git your name, sign in to GitHub, and install YesMerge:

```bash
git config --global user.name "<your name>"
git config --global user.email "<your mail address>"
gh auth login                          # opens your browser
uv tool install --python 3.14 yesmerge  # without --python, Python 3.12 or 3.13 gets an empty release
yesmerge standards install             # also adds hooks to ~/.claude/settings.json
yesmerge config worker-token           # runs claude setup-token, which opens your browser
```

`yesmerge config worker-token` writes the token of `claude setup-token` into
`~/.config/yesmerge/worker.env`, so the token passes through no chat. Then check the
machine with `yesmerge doctor`, which exits 1 when a required part is missing. Run
`yesmerge config worker-token` again when the doctor warns that the file holds no
`CLAUDE_CODE_OAUTH_TOKEN`. The sample runs with the other warnings of the doctor.

Try one pass of the cycle on the sample project, a small task list on SQLite. A small fix merges
alone with its evidence, and a schema migration waits for your yes. The sample needs none of the
scheduled jobs:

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

When a launch prints `throttled` and the free memory, run it again after the first worker ends. When
no worker runs yet, close other programs, or lower the limit as [the
manual](https://github.com/yesmerge/yesmerge/blob/main/docs/manual.md#the-memory-of-a-launch) says. Read the
waiting PR, run `claude` in `~/tasklist`, and type your yes with the number of the PR, such as
"yes, merge #4".

When you are done, delete the repository with `gh auth refresh -s delete_repo` and then
`gh repo delete tasklist`. Run `yesmerge uninstall` to see what
YesMerge wrote on your machine, then `yesmerge uninstall --yes` and `uv tool uninstall yesmerge` to
remove it. *Install* and *Try the sample
project* of [the manual](https://github.com/yesmerge/yesmerge/blob/main/docs/manual.md#install) give each step in full.

## The numbers

A snapshot of 2026-12-11. One operator ran the tool on their own projects. No team and no outside
project took part.

- 1,187 PRs of YesMerge's own repository merged through the gate from 2026-09-27 to 2026-12-10.
- 810 of them, 68%, merged at tier auto, without the operator's yes.
- 64 of 824 reviewed PRs merged before 2026-11-13 later brought an escape, 7.8%. A defect that
  nobody noticed yet is no escape, so the true rate is at least 7.8%.
- On code, a blind judge accepted 82% to 98% of the reviewers' findings, across three reviewer
  models and two judges, on 35 PRs.
- The three reviewers together named 12 of 41 code escapes. The review is one layer, and the tests
  and the end-to-end check carry most of the weight.

## Safety and limits

- **Agents act on your behalf.** Agents run commands on your machine, push branches and merge code.
- **The guard is no security boundary.** The guard protects against a mistake of an agent. It does
  not stop an agent that works around it on purpose.
- **You answer for what the agents do.** That covers each command they run and each change they
  merge.
- **Your code goes to the agents' vendors.** The workers and the reviewers send your code to their
  vendors: Anthropic, OpenAI or Google.
- **No usage data goes to the maintainer.** YesMerge sends no telemetry.

YesMerge works with Claude Code, Codex and the Antigravity CLI. It is not affiliated with Anthropic,
OpenAI, Google or GitHub.

Some analysis views of the maintainer's own setup are not released yet.

## How the code was written

Agents wrote YesMerge through its own cycle: the design specs, the plans, the code, the tests and
the documents. Reviewers of Claude, Codex and Gemini reviewed each PR, and agents ran the end-to-end
checks and the production checks. The maintainer chose the direction, approved each PR at tier
human, and answers for the code.

## Documentation

- [The setup guide](https://github.com/yesmerge/yesmerge/blob/main/docs/setup.md): the order of the setup steps, who takes each
  step, and the questions of the setup.
- [The manual](https://github.com/yesmerge/yesmerge/blob/main/docs/manual.md): each command, setting and file.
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
