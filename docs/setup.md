# Set up YesMerge

This guide sets up YesMerge on a machine and in one project. You are the Claude Code session that
takes the steps. The human opens Claude Code in the project's folder and types one sentence:

> Set up YesMerge for this project as https://github.com/yesmerge/yesmerge/blob/release/docs/setup.md says.

The sentence works on a machine without YesMerge, because the first steps install it. [The
manual](manual.md) holds the facts of each step, such as the commands of each platform.

## Rules for every step

- **Owner**: Each step names its owner. The tool takes a step that has one right result, such as a
  file write, a label or a scheduled job: you run the command. Claude, that is you, takes a step
  that needs a read of the project, such as the test command. The human takes each sign-in, each
  secret, each prompt of a password and each choice of a preference.
- **The doctor**: From step 4 of *2. Set up the machine* on, run `yesmerge doctor` after each
  step, and `yesmerge doctor --project .` once the project holds `yesmerge.toml`. Each output ends
  with the setup steps in order and the next step. Leave each failure, warning and setup step that
  a later step of this guide takes to that step. Repair every other failure before you go on.
- **Secrets**: Ask the human for no token, no webhook address and no ntfy topic in the chat. The
  human writes each secret in a terminal of their own, outside Claude Code, because a command that
  the human runs with `!` in the chat puts its output into the chat. Check the result with the
  doctor.
- **Questions**: Read the repository first. Ask the human each question of *The interview* that
  the repository cannot answer. The repository never answers a question about a preference, such
  as question 7 or 8, and a file that you wrote in this setup answers no question. Show the options
  of each question with the recommended option first.
- **Answers**: Ask the questions of one step in one message, and end your turn. Take the step
  after the human answers. Take the recommended option when the human's answer leaves the choice
  to you.
- **A yes**: Ask the human for a yes before you create a GitHub repository and before you push to
  the default branch.

## 1. Find the path

Read the folder of the session, and pick one path:

| The folder | The path |
|---|---|
| holds `yesmerge.toml` | a second machine: a clone of a project that YesMerge already runs |
| holds a git repository with code, and no `yesmerge.toml` | an existing project |
| is empty, or holds no commit | a new project |

Tell the human the path in one sentence, and go on.

## 2. Set up the machine

Skip each step whose result the machine already holds, such as a program on the PATH. On native Windows, take the changes of
*Install on native Windows* of the manual.

1. Claude: install `git`, `gh` and `uv`, as step 2 of *Install* of the manual says for the
   platform. Your commands run without a terminal, so the human runs each install that asks for a
   password, such as the Homebrew installer or `sudo apt install git`. Show the human the command,
   and wait until the human says that the install ended.
2. The human: sign in to GitHub with `gh auth login`, in a terminal of their own.
3. Claude: read `git config --global user.name` and `git config --global user.email`. Ask the human
   for each value that is missing, and set it.
4. The tool: `uv tool install --python 3.14 yesmerge`, then `yesmerge standards install`. Keep
   `--python 3.14`.
5. The human: run `yesmerge config worker-token` in a terminal of their own. Wait until the human
   says that the command ended.
6. Optional, Claude: when the human uses the Codex CLI or the Antigravity CLI, run
   `yesmerge standards install` again after its sign-in.
7. Optional, the human: the auto mode rule of step 9 of *Install* of the manual, for the Claude
   app. Name the step to the human, and leave it to the human.

The machine is ready when `yesmerge doctor` exits 0.

## 3. Set up the project

On a second machine, take only steps 6, 9 and 10, and the machine's part of questions 4 and 5 of *The
interview*.

1. Claude: give the project a GitHub repository. In a folder without a commit, run `git init` when
   the folder holds no git repository, and write a first commit, such as a `README.md`. When no
   remote of the folder names a GitHub repository, ask question 1 of *The interview*, and run
   `gh repo create <the name> --private --source . --push`, or with `--public`. Otherwise make the
   project's GitHub repository the remote `origin`, because `yesmerge project add` reads `origin`.
   Check with `gh repo view` that `gh` reads it, and push the first commit to it when it holds no
   commit.
2. The tool: `yesmerge init .`.
3. Existing project, Claude: for each key that `yesmerge init` warns the project's settings keep,
   such as `outputStyle`, show the human the project's value and the template's value. Set the
   template's value when the human agrees. Remove each rule of the project's own `AGENTS.md` text
   that the reading list above it now covers.
4. Claude: ask questions 2, 3, 7 and 8 of *The interview*. After the human answers, write the
   answers into `yesmerge.toml`. When the project has no tests yet, write into `[checks]` the
   commands of the test setup that you plan. Write the steps that a new worktree needs, such as `uv sync`, into `[setup]`.
   Write no `[setup]` step that deletes what a check left behind, because a worker runs the checks
   many times between two runs of the `[setup]` steps.
   In a new project, write the parts that you plan into a list of building blocks, such as
   `docs/architecture.md`, and replace the placeholder of the building blocks in `AGENTS.md` with
   the path of the list.
5. Existing project, Claude: write the project map, the documents that every worker reads. Read
   the manifests, such as `package.json` or `go.mod`, and the CI workflows first. A component is a
   part of the project with its own language or its own toolchain, such as a web client beside a
   Go server.
   - **The list of building blocks**: Write one line per building block, with its path and its
     job. Keep the project's own list when one exists, and add each part that it lacks.
   - **The toolchain profile**: Add to the list one table with one row per component. Give each
     row the path, the language and the command that runs the tests of the component alone. Add
     how the toolchain reaches the PATH of a headless worker, the paths of generated or vendored
     files, and what this machine cannot run. Name a command of `[setup]` or `[checks]` by its key, and write
     no copy of the command. Run the test command of each row once, when this machine can run it.
     Write "no tests yet" for a component without tests. The readiness trial of step 9 confirms
     each command of `[setup]` and `[checks]`.
   - **The conventions file**: Write one file, such as `docs/conventions.md`, with one part per
     component and the rules of its language. For a Python component, copy the template that
     `yesmerge doctor --project .` names. Name the file in `[review] coding_standards` of
     `yesmerge.toml`.
   - **The instruction files**: Read the `README`, `CLAUDE.md`, `AGENTS.md` and each other
     instruction file, such as `.cursorrules`. Check each file against the code, and remove each
     contradiction and each stale text. Rewrite each line that contradicts the code to what the
     code does, such as `node:test` in place of a Jest rule in a project without Jest. Make each
     such rewrite yourself, in this step, without a question to the human.

   Then replace the placeholder of the building blocks in `AGENTS.md` with the path of the list.
6. The tool: `yesmerge project add .`.
7. The tool: `yesmerge service install .`. *The launchd jobs* of the manual says where the command
   runs. When the output names `sudo loginctl enable-linger`, take these steps:
   - The human runs that command in a terminal of their own. Wait until the human says that the
     command ended.
   - When the output of the install holds no line that starts with `loaded`, run the install again.
8. Claude: commit the new and the changed files, and push the commit to the default branch.
9. The tool: `yesmerge project trial .`, the readiness trial of *Set up a project* of the manual.
   Give its Bash call the time of two whole rounds and a third run of the tests and the coverage
   command, each with a wait for the test slot. Round 1 runs the `[setup]` steps and then the
   checks. Round 2 runs the checks and then the `[setup]` steps. Before each run of the trial,
   remove each `[setup]` step that deletes what a check left behind, as step 4 says. Act on each
   failure and warning of the trial as the list below says. Then commit, push, and run the trial
   again.
   - **A command that failed in both rounds**: The project lacks a setup step. Fix the `[setup]`
     step or the `[checks]` command that the trial names, such as with a step that installs the
     toolchain.
   - **A command that passed in one round and failed in the other**: The command fails on a rerun
     in one worktree, such as a test that counts the files that its first run left behind. Fix
     that command or its test yourself, without a question to the human, so that a rerun passes.
   - **The check `clean worktree` or `clean worktree after setup`**: Add each file that the check
     names to `.gitignore`, such as a coverage report of the tests.
   - **The warning of the coverage probe**: When the trial warns that the coverage report left out
     its probe file, let the report list each source file, such as with a test that loads each
     source file.

   When the project has no tests yet, skip this step. Run the trial after the PR of the test setup
   merges.
10. The human: accept the trust prompt of Claude Code in the project's folder. A session that the
    human opened in that folder already holds the trust. The human also runs
    `yesmerge project worktrees-entry <the project's folder>` in a terminal of their own.
11. Claude: ask questions 4, 5 and 6 of *The interview*, and take the steps of each answer.
12. Claude: when the project has no tests yet, file the test setup as the first issue, with
    `yesmerge backlog file`.
13. Existing project, Claude: file the checkup issue. Ask questions 9, 10 and 11 of *The
    interview*. Search the open issues for the title `Checkup of the project`, and file no second
    checkup issue. Then invoke the `project-checkup` skill, and file the issue as its section
    *Filing the checkup issue* says. When step 12 filed an issue, add
    `--after <the issue of the test setup>` to the command, so that the checkup reads the project's
    tests.

The project is ready when each step of this section ran, and `yesmerge doctor --project .` says
that every setup step is done and prints no warning that a step of this guide repairs. A project
without tests is ready while only the step of the readiness trial is missing. Then tell the human
the first command, such as `yesmerge runner launch backlog/<n>` for the first issue.

## The interview

### Question 1: Should I create a GitHub repository, private or public?

YesMerge needs a GitHub repository, because the issues, the PRs and the merge live on GitHub.

| Option | What it means |
|---|---|
| The project already has a repository | You use it, and ask nothing. |
| A new private repository | Only the human sees the code, the issues and the agents' comments. |
| A new public repository | Everyone sees them, also each log line that an agent posts. |

Recommend private. A private repository can become public later. A public repository that becomes
private can leave copies behind.

### Question 2: I found these test, lint and coverage commands. Are they right?

The gate needs three commands in `[checks]` of `yesmerge.toml`: `precommit` for the lint, `tests`
for the whole suite, and `coverage` for the changed lines. A PR merges only when all three pass.
Write `"none"` for `precommit` or `coverage` when the project has no such command. *Set up a
project* of the manual says what each `"none"` turns off.
Find the commands in the project, and run each one on the default branch before you ask.
When the project has tests and a coverage command, check that the `tests` command writes the
report that diff-cover reads. When the `coverage` command builds the report, such as from Go's
`cover.out`, move that step to the end of the `tests` command. Then add a temporary source file that
no test loads, run the `tests` command, and delete the file. When the report leaves out the file,
change the `tests` command or add a test. The paragraph "diff-cover skips each changed file" of
*Set up a project* of the manual says how.

| Option | What it means |
|---|---|
| Accept the commands | You found them in the project, and each one passed on the default branch. |
| Correct a command | The human names the command that the human runs by hand today. |
| The project has no tests yet | You plan a small test setup, and a worker builds it as the first PR. |

Recommend that the human accept the commands when all three pass now. A command that fails on the
default branch blocks every PR. Keep the coverage limit at its default. When a command passes once
and fails on a second run, keep the command, and fix its test at step 9 of *3. Set up the project*,
after the trial shows the failure.

### Question 3: How does the project deploy, and which command proves that production works?

After a merge, YesMerge can run a deploy command and a probe. A probe is one check that production
still works, such as a request to a health page. The answer goes into `[deliver]` of
`yesmerge.toml`.

| Option | What it means |
|---|---|
| Nothing runs in production | A library or a script has no deploy. The delivery ends at the merge. |
| The code runs from this machine | The deploy is `git pull --ff-only` in the project's folder. |
| A real deploy | The human names the deploy command, and one command that checks the live service. |

Recommend the first option when the human is not sure. Add a probe once a real service exists.
Choose a stable probe, because the next PR merges only after the probes of the last delivery pass.

### Question 4: Do the agents write on GitHub under a name of their own?

| Option | What it means |
|---|---|
| No App | The agents post under the human's own login. GitHub cannot tell their words from the human's. |
| A GitHub App | The agents post as a bot. The human takes three steps in the browser, as *A GitHub App for the agents* of the manual says, and you run `yesmerge github-app add`. |

Recommend no App for a sample project, and the App before the first real project. Once each owner
of the human's projects has an App, set `human_github_login` as step 8 of *Install* of the manual
says. When the agents wrote under the human's login before, set `human_github_login_since` first.
Set each key with `yesmerge config set <the key> <the value> --quote "<the human's whole message>"`.
From then on, the human can answer an agent from a phone, by a comment on GitHub.

### Question 5: Where do notices go?

A notice tells the human that a PR or a decision waits. *Notices* of the manual names the file and
the variable of each channel.

| Option | What it means |
|---|---|
| The desktop banner alone | No setup. The human sees a notice only at the machine. |
| ntfy | A free phone app with push messages. The human chooses a topic name, which is a secret. |
| Slack | A channel with the history and a button to the PR. It needs a Slack workspace and a webhook. |

Recommend ntfy. Its setup takes about two minutes, and the phone rings when a PR waits. Add Slack
later for a human who already works in Slack. The human runs `yesmerge config notices` in a
terminal of their own, as the rule **Secrets** says.

### Question 6: Does the runner start backlog issues on its own?

The switches of `yesmerge project set` hold the answer. Ask the question only on the one machine that
runs the runner of the project.

| Option | What it means |
|---|---|
| Runner off | The human starts each worker, with `yesmerge runner launch backlog/<n>`. |
| Runner on, backlog off | The runner looks after the open PRs, and starts no new issue. |
| Runner on, backlog on | The runner starts the waiting issues, up to the daily cap. |

Recommend the runner off for the first three issues. Each worker spends the human's Claude plan, so
the human sees the cost of one issue first. Then turn both switches on with a small cap, on the one
machine that runs the project's workers, with
`yesmerge project set <owner/name> --runner on --backlog on --cap 5`.

### Question 7: Which kinds of change always wait for your yes?

The tier-human list names the kinds of risky change, such as a schema migration or a secret.
`yesmerge doctor --project .` prints the list, and *Who approves what* of the manual gives the keys.

| Option | What it means |
|---|---|
| Keep every switch at `human` | Each risky PR waits for the human. |
| Set a switch to `auto` | PRs of that kind merge without the human. |
| Add an own item | Every change under a path that the human names, such as `src/billing/`, waits for the human. |

Recommend every switch at `human` at the start. Keep destructive operations and secrets at `human`
always. The more useful question for a beginner is the third row: name the one folder where a
mistake costs the most.

### Question 8: Does every PR wait for your yes in the first week?

`yesmerge init` writes `approve_every_pr = true` into `yesmerge.toml`.

| Option | What it means |
|---|---|
| Keep the line | Every PR waits for the human. Each request says whether the PR would have merged alone. |
| Remove the line | A safe PR merges without the human from the first day. |

Recommend that the human keep the line for the first week. The human learns how the tool sorts the
PRs, at the price of one yes per PR. Remove the line once the sorting matches the human's own
judgment.

### Question 9: In which stage is the project?

The checkup ranks its findings by the answers of questions 9, 10 and 11. The checkup issue holds
the three answers.

| Option | What it means |
|---|---|
| A prototype | The project tries an idea, and no one depends on it yet. |
| A product with first users | A few people use the project, and a defect reaches them. |
| A product in steady use | People depend on the project every day, and a defect costs money or data. |

Recommend the option that the history of the repository and the answer of question 3 show.

### Question 10: What hurts most today?

| Option | What it means |
|---|---|
| Slow or flaky checks | The checks take long, or fail at random. |
| Defects that reach production | A change breaks something that worked before. |
| Code that is hard to change | A small change touches many files. |
| Nothing hurts yet | The checkup ranks its findings by the stage of the project alone. |

Recommend the option that the facts of this setup show, such as a command that failed in one
round of the readiness trial. The human can also name a pain in their own words.

### Question 11: How much improvement work do you accept?

| Option | What it means |
|---|---|
| None | The checkup still lists its findings, and the human picks none of them now. |
| Quick wins | The human picks small PRs that each skip the design spec. |
| A steady share | The human also picks long-run investments, such as a major upgrade of a tool. |

Recommend quick wins. A quick win costs one small PR, so the human sees what the checkup is worth
before a larger investment.
