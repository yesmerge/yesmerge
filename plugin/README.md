# The plugin yesmerge

The plugin `yesmerge` brings the development cycle of YesMerge into Claude Code. A session takes a
GitHub issue through a design, an implementation, an end-to-end check and independent reviews to a
PR. The PR merges through a gate that asks for the evidence of each step. A risky PR, such as a
schema migration, waits for your yes.

## Set it up

The plugin needs the `yesmerge` program, which a plugin cannot install. The program needs `git`,
the GitHub CLI `gh` and [uv](https://docs.astral.sh/uv/).

1. Install the program, and check the machine:

   ```bash
   uv tool install --python 3.14 yesmerge
   yesmerge standards install
   yesmerge doctor
   ```

2. Set up a repository, as
   [the setup guide](https://github.com/yesmerge/yesmerge/blob/release/docs/setup.md) says. The
   command `yesmerge project add` installs the plugin, and enables `yesmerge@yesmerge` in the
   repository's `.claude/settings.json`. When Claude Code knows no marketplace `yesmerge` yet, the
   command first adds the marketplace at the release tag of the installed program, such as
   `yesmerge/yesmerge#v0.1220.1`, so the plugin matches the program.

To install only the plugin, run these lines in a Claude Code session:

```text
/plugin marketplace add yesmerge/yesmerge#release
/plugin install yesmerge@yesmerge
```

The branch `release` holds the newest release. Once the program from PyPI runs, the next session
start moves the marketplace to the release tag of the program, and installs the plugin of that tag
again.

Each hook looks for the program on `PATH`, then in `~/.local/bin/`. When neither `PATH` nor
`~/.local/bin/` holds the program:

- In a project that chose YesMerge, the guard refuses every tool call that it judges, and prints
  why. Each other hook prints the reason and does nothing more.
- In every other project, only the `SessionStart` hook prints the reason.

A project chose YesMerge when the session's folder, the folder in which the session started, or a
folder above one of the two holds `yesmerge.toml`.

## What to ask

In a project that is set up, ask Claude Code for one of these:

- "What needs me?" lists the PRs and the issues that wait for you.
- "Work backlog issue #12" takes the issue through the development cycle, up to a PR.
- "Review PR #15 with the skill yesmerge:clean-code-review" reads the PR and reports each finding.

## What the plugin holds

- 10 skills, such as `yesmerge:clean-code-review`. Claude Code loads a skill when a step of the
  development cycle names it. It loads `yesmerge:needs-me` when you ask what needs you.
- 3 output styles: `yesmerge:yesmerge-standards` holds the three standards of YesMerge,
  `yesmerge:yesmerge-reader` holds the writing standard and the coding standard, and
  `yesmerge:plain-writing` holds the writing standard.
- 5 hooks, each run by the script `hooks/yesmerge-hook`, which starts the `yesmerge` program.

## What each hook runs

| Event | Command | What it does |
|---|---|---|
| `PreToolUse` of Bash, PowerShell, Monitor, Edit, Write, MultiEdit and NotebookEdit | `yesmerge hook guard --plugin` | judges the tool call by the guard's rules, and logs each call that a rule matches |
| `Stop` | `yesmerge hook stop --plugin` | checks the line that ends the turn, logs the turn end, and sends the notice of a turn that waits for you |
| `SessionStart` | `yesmerge hook session-start --plugin` | gives the session the GitHub App that you set up for the agents, so that the agents do not write to GitHub in your name |
| `SessionEnd` | `yesmerge hook session-end --plugin` | ends the session's lease on its branch |
| `MessageDisplay` | `yesmerge hook message-display --plugin` | puts the local time above each message that you see |

The guard acts only in a project that `yesmerge project add` registered. The `Stop` hook acts in such
a project, and in a session that worked on a branch of one. The
`MessageDisplay` hook acts in each project in which the plugin is on. The `SessionStart` hook changes
nothing on a machine without such a GitHub App.

The guard stops some tool calls on purpose, such as a push to the default branch or an edit that
disables this plugin in the project's `.claude/settings.json`. You install the plugin to get these
stops.
In the default mode, a stopped call runs once the session confirms the warning with the code that
the guard prints. The guard refuses a few calls every time, and only you can run them.

## Privacy

The maintainer of YesMerge runs no server, and gets no data from the plugin or from the program. The
plugin sends no telemetry.

### What the plugin keeps on your machine

The hooks read git in the project's checkout. They read and write the database and the logs of
YesMerge in `~/.local/state/yesmerge/`. A log line of the guard holds the start of the judged command
or the path of the file, the session's folder and the id of the session. A log line of the `Stop` hook
holds the line that ended the turn, the branch, the session's folder and the id of the session. At a
turn that waits for a job, it also holds the number and the program of each process of a Bash call that
waits for input. The records stay until you delete them.
`yesmerge uninstall --yes --purge` deletes them with the rest of YesMerge.

### What the plugin sends

The hooks send data only to GitHub and to the addresses that you set:

- **GitHub, from the `SessionStart` hook**: when you set up a GitHub App for the agents, the hook
  signs a request with the App's private key, and asks `api.github.com` for a new token. The key
  stays on your machine. The token goes into a settings folder of `gh` on your machine.
- **GitHub, from the guard**: before an agent posts a text that holds a secret, the path of your home
  folder or a name that you listed as private, the guard asks GitHub through `gh` whether the
  repository is private. The request names the repository, and not the text.
- **Slack message, from the `Stop` hook**: the notice of a turn that waits for your yes or your
  decision, posted to a Slack incoming webhook. It holds the repository, the PR or the issue that
  waits, and the session's title. One button opens the PR or the issue, and one button opens the
  session in the Claude app.
- **ntfy message, from the `Stop` hook**: the notice's class and the repository as the title, the
  first line of the text, a priority, and the page that a tap opens, posted to an ntfy topic.

The `Stop` hook also shows the notice as a desktop banner on macOS and Windows. The banner needs no
setting and stays on your machine. Each message goes out only when a setting names its address:

- The Slack message takes the first of these that is set: the environment variable
  `YESMERGE_SLACK_WEBHOOK_URL`, then `SLACK_YESMERGE_WEBHOOK_URL` in the file that
  `[attention] webhook_env_file` of the project's `yesmerge.toml` names, then the same variable in
  the machine's notices file, then a variable of `[attention] webhook_variables` in the project's
  file.
- The ntfy message takes the first of these that is set: the environment variable
  `YESMERGE_NTFY_TOPIC_URL`, then a variable of `[attention] ntfy_variables` in the project's file,
  then `NTFY_TOPIC_URL` in the machine's notices file.

The machine's notices file is `[notices] environment_file` of `~/.config/yesmerge/config.toml`, by
default `~/.config/yesmerge/notices.env`.

The skills tell Claude to run `yesmerge`, `git` and `gh`. Those commands send your code and your PRs
to GitHub, and to the vendors of the reviewers that you signed in to, such as OpenAI for Codex.

## Help

- A bug or a question: open an issue at <https://github.com/yesmerge/yesmerge/issues>.
- A security hole: report it in private, as
  [SECURITY.md](https://github.com/yesmerge/yesmerge/blob/main/SECURITY.md) says.
- Every other matter: write to hello@yesmerge.dev.

## How to remove it

Run `claude plugin disable yesmerge@yesmerge` to turn the plugin off in a project.
Run `claude plugin disable yesmerge@synced` to turn off a plugin that you installed from the
directory of claude.ai.
Run `yesmerge uninstall` in a terminal to see what YesMerge wrote on the machine, and
`yesmerge uninstall --yes` to remove it with the plugin of the marketplace `yesmerge`.
