# The YesMerge manual

This manual describes each command, setting and file of YesMerge. [The README](../README.md) shows
what the tool does, in a short tour.

YesMerge keeps every fact the cycle creates in one SQLite file,
`~/.local/state/yesmerge/yesmerge.db`, and reads every other fact from the system that owns
it: GitHub, git, the Claude CLI and the operating system, and the CLIs of Codex and `agy` when
the machine has them.

## Before you install

YesMerge needs these programs and accounts on the machine. `yesmerge doctor` checks each row whose
last column names it, and exits 1 when a required row fails.

macOS has the most use so far. The tests of a whole cycle on real Linux and Windows machines are still
under way.

| What | Why YesMerge needs it | Checked by |
|---|---|---|
| macOS, Linux or WSL2 with systemd, or native Windows | the scheduled jobs run under launchd on macOS, under systemd on Linux and WSL2, and under the Task Scheduler on native Windows | `yesmerge doctor` checks systemd on WSL2 |
| Claude Code, the `claude` CLI | every worker, reviewer and challenger is a Claude Code session | `yesmerge doctor` |
| A Claude subscription, such as Pro or Max | the workers run on the subscription, and the runner paces its launches by the subscription's weekly limit | nothing |
| The token of `claude setup-token` in `~/.config/yesmerge/worker.env`, as `CLAUDE_CODE_OAUTH_TOKEN=<the token>`, which `yesmerge config worker-token` writes | the token signs in each worker and each headless run; without the file the runner launches no worker | `yesmerge doctor` fails on a missing file, and only warns on a file without the token |
| `git` | the worktrees, the branches and the merges | `yesmerge doctor` |
| `gh` 2.94.0 or newer, signed in to GitHub with `gh auth login` | every read and write of a PR, an issue or a label; `yesmerge backlog file --parent` runs `gh issue edit --parent`, which gh 2.94.0 added | `yesmerge doctor` checks the program, its version and `gh auth status` |
| A GitHub repository for each project | the PRs, the issues and the merge gate live on GitHub | `yesmerge project add` |
| uv 0.9.17 or newer | the install below; `uv self update` updates an older uv, and uv fetches Python 3.14 for the tool when the machine has none | `yesmerge doctor` checks the program, not its version |
| 3 GB of free memory, and up to 1.5 GB more for each worker that already runs | `yesmerge runner launch` and the runner refuse a launch below it, as *The memory of a launch* says | nothing |

Two more CLIs are optional. Each one adds a reviewer of another model family:

| What | What it adds | Checked by |
|---|---|---|
| The Codex CLI `codex`, signed in to a ChatGPT plan | the Codex reviewer of round 1 and of the later rounds, and the Codex inventor of the direction check when `[direction] inventors` names `codex` | `yesmerge doctor` names it when the PATH does not find it, and fails nothing |
| The Antigravity CLI `agy`, signed in to a Google plan | the Gemini reviewer of round 1 | as for `codex` |

Without either CLI, round 1 runs the Claude reviewer alone, and each later round runs Claude in
place of Codex. The cycle still runs to the merge, but a model then reviews the work of its own
family.

## Install

Take these steps on macOS. Each sign-in opens a browser, so you take the sign-ins yourself. On native
Windows, take the steps with the changes that *Install on native Windows* lists. On Linux, step 2 differs.
Install `git` from the package archive of your distribution, such as with `sudo apt install git`. Install
`gh` as [its page for Linux](https://github.com/cli/cli/blob/trunk/docs/install_linux.md) says. Install uv
as [its install page](https://docs.astral.sh/uv/getting-started/installation/) says. Then run the last
three commands of step 2.

1. Install Claude Code, and sign in with your Claude subscription. Its installer puts `claude` into
   `~/.local/bin`, where `uv tool install` later puts `yesmerge` too. When the installer says that
   `~/.local/bin` is not in your PATH, run the line that it prints.
2. A new Mac has no Homebrew. Install it as [brew.sh](https://brew.sh) says, and run the lines that
   its installer prints under "Next steps", which add `brew` to the PATH. Then install the other
   programs, sign in to GitHub, and give git your name and mail address. The sample project's first
   commit and each commit of a worker carry them:

   ```bash
   brew install git gh uv
   gh auth login
   git config --global user.name "<your name>"
   git config --global user.email "<your mail address>"
   ```

3. Install YesMerge: `uv tool install --python 3.14 yesmerge`. The tool runs on Python 3.14, and uv
   fetches Python 3.14 when the machine has none.
4. Write the standards, the skills and the hook below the home folder: `yesmerge standards install`
5. Create the long-lived token with `yesmerge config worker-token`, in a terminal of your own. The
   command runs `claude setup-token`, which opens a browser and prints the token. The command then
   writes the token into `~/.config/yesmerge/worker.env` as the line
   `CLAUDE_CODE_OAUTH_TOKEN=<the token>`, as *The token of the workers* below says.
6. Check every step with `yesmerge doctor`, which names each part that is missing.
7. Optional: install `codex` or `agy`, and sign in. Then run `yesmerge standards install` again, so
   that the install links the skills for the new CLI.
8. Optional: register a GitHub App for the agents, as the section *A GitHub App for the agents*
   says, once for each user or organization that owns the repositories of your projects. GitHub then
   tells the words of the runs below from yours. Once each owner has an App, write the line
   `human_github_login = "<your GitHub login>"` at the top of `~/.config/yesmerge/config.toml`. Only
   the comments of that login count as your words for the agents, and `yesmerge comments` marks each
   of them `the human`. When the agents wrote under your login before, add below it the line
   `human_github_login_since = <the time from which only you write under the login>`, such as
   `2026-12-19T10:00:00Z`. An older comment of the login then does not count. Without the line
   `human_github_login`, only the answers of `yesmerge answer` count as your words.
9. Optional, for the Claude app: add by hand the auto mode rule of the section *The archive of a
   finished session*. A session that takes the other steps for you names this step, and leaves it to
   you.

[The setup guide](setup.md) gives the order of these steps and of the steps of a project, and who
takes each step. Claude Code takes the steps for you when you type the sentence of the guide into a
session in the project's folder.

### Install on native Windows

Run the commands in PowerShell, and change these steps of the section *Install*:

- **Step 1, Claude Code**: Run `irm https://claude.ai/install.ps1 | iex`. Sign in after step 2, in the
  new window that step 2 opens.
- **Step 2, the other programs**: Install Git for Windows from [its download
  page](https://git-scm.com/downloads/win), with its default options, and the `.msi` file of `gh` from
  [cli.github.com](https://cli.github.com). Install uv with the command below. The command also adds
  `~/.local/bin`, the folder of `claude` and `yesmerge`, to the PATH. Then open a new PowerShell window,
  so that the PATH holds each program, and run the last three commands of step 2.

  ```powershell
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  ```

- **Step 5, the token**: After `claude setup-token` prints the token, `yesmerge config worker-token`
  asks for the token in a hidden prompt. Copy the token from the window, and paste it into the prompt.

Windows PowerShell 5.1 knows no `&&`. Run the two commands of a line such as
`cd ~/dev/newproject && claude` one after the other.

### The token of the workers

`yesmerge config worker-token` runs `claude setup-token`, and writes the token that it prints into the
file of `[usage] worker_environment_file`, by default `~/.config/yesmerge/worker.env`. The command
replaces each line `CLAUDE_CODE_OAUTH_TOKEN=` of the file, keeps every other line, and gives the file
the mode 600, which lets only you read it on macOS, Linux and WSL2. So the token passes through no chat.

On macOS, Linux and WSL2, the command reads the token from the output of `claude setup-token`, so
the token passes through no clipboard either. On native Windows, and when that output holds no
token, the command asks for the token in a hidden prompt, and you paste the token there. The command refuses to run inside a Claude session, such as a command with the prefix `!`,
and in a shell without a terminal, because the token would then reach the chat or a log. A failed
`claude setup-token` leaves the file as it was. Run the command again when the doctor warns that the
file holds no `CLAUDE_CODE_OAUTH_TOKEN`, or when a worker fails on its sign-in.

## A GitHub App for the agents

A GitHub App is a program that is registered on GitHub and writes under a bot name of its own, such
as `msoikis-yesmerge[bot]`. Register one private App for each user or organization that owns the
repositories of your projects, because GitHub lets only the account that owns a private App install
it. YesMerge checks and stores the App, and renews its token, which lives one hour.

Take these steps for each owner, with the owner's login in place of `<owner>`:

1. Sign in to GitHub as the user, or as an owner of the organization. Open the link of the owner, and
   press *Create GitHub App*:
   - for a user:
     `https://github.com/settings/apps/new?name=<owner>-yesmerge&url=https://github.com/yesmerge/yesmerge&public=false&webhook_active=false&contents=write&issues=write&pull_requests=write&workflows=write&actions=read&checks=read&statuses=read`
   - for an organization:
     `https://github.com/organizations/<owner>/settings/apps/new?name=<owner>-yesmerge&url=https://github.com/yesmerge/yesmerge&public=false&webhook_active=false&contents=write&issues=write&pull_requests=write&workflows=write&actions=read&checks=read&statuses=read`
2. On the page of the App, note the App ID, and press *Generate a private key*. Your browser
   downloads the key file.
3. Press *Install App*, and choose the repositories of your projects.
4. Run `yesmerge github-app add --owner <owner> --app-id <the App ID> --key <the downloaded file>`.

The link gives the App these permissions, and no webhook:

| Permission | Value | Used by |
|---|---|---|
| `contents` | write | a push, a merge |
| `issues` | write | issues, labels, comments |
| `pull_requests` | write | PRs, reviews, replies |
| `workflows` | write | a push that changes `.github/workflows/` |
| `actions`, `checks`, `statuses` | read | the CI facts of the gate |

So the App can write code, issues, PRs and workflow files. It cannot change the settings of a
repository, delete a repository or invite a person.

`yesmerge github-app add` checks on GitHub that the App is installed on the account `<owner>`, in any
spelling of the login, and that GitHub gives a token for exactly the permissions of the table. It then
stores the App in `~/.config/yesmerge/github-apps/<owner>/`, and prints the bot's login and the
repositories that the App reaches. A failed check stores nothing. A second `add` for the same owner
replaces the App. When you gave the App another permission, `add` names it in one line, and no token
of the agents gets it. Delete the downloaded key after `add`, as its last line says.

YesMerge reads the comments, reviews, issues and PRs of the bot of each App that this machine stored,
as it reads those of a collaborator. GitHub gives a bot the role `CONTRIBUTOR` or `NONE`, so YesMerge
leaves out the texts of every other bot of these roles. A second machine reads the bot's texts only
after `add` there, with the same App ID and a key of its own from step 2. YesMerge refuses a text for
a public repository that holds a token of the App, as it refuses every other GitHub token.

Each worker, reviewer run and challenger of a project of `<owner>`, each Claude session that you open
in a repository of `<owner>` with the plugin, and each write of YesMerge to a repository of `<owner>`,
such as a comment of the runner, then posts and pushes as the App. The agents' `gh` calls in such a
session can write only to the repositories of `<owner>`: GitHub refuses a write to a repository of
another owner, because the App reaches only the repositories of its own owner. YesMerge's own reads,
and its writes to a repository of an owner without an App, run under your own sign-in of gh or git. Your own
`gh` and `git` in a terminal stay signed in as you. A line `GH_TOKEN=` in
`~/.config/yesmerge/worker.env`, the token of an earlier agents' account, has no effect, and
`yesmerge doctor` asks you to remove it.

The runner renews the token in each pass, and so does each write of YesMerge and the start of each
worker and session. The `gh` and `git` calls of a session read the token of the last renewal at each
call, so a session that runs longer than an hour keeps working. When no runner pass and no write of
YesMerge runs for an hour, the token ends, and the session's `gh` calls fail with `HTTP 401` until the
next renewal.

YesMerge signs each request of the App with the program `openssl`. macOS ships it. On Windows,
YesMerge takes the openssl of Git for Windows. On Linux, install the package `openssl` first, or
`add` names it.

## Install a release

`CHANGELOG.md` lists the changes of each release. YesMerge stays at version 0.x while its commands,
its settings and its files still change.

When the program comes from PyPI, the first session start of each day runs `yesmerge upgrade --check`
in the background, which writes the newest GitHub release into the upgrade state file `upgrade.json`
beside the database. When that release is newer than the program, the next session that you open
tells you the new version, your version and the link of its release notes, and asks whether to
upgrade. A session asks at most once a day. Answer one of these:

- "upgrade": the agent says what happens next, and runs `yesmerge upgrade <the version>`. On macOS
  and Linux the upgrade installs the release from PyPI at once, in about a minute, and then moves the
  plugin to it, as the pin below says. A command of a session meanwhile waits until the install ends.
  The new plugin loads at the next session or after `/reload-plugins`. On native Windows the upgrade
  waits for your next Windows sign-in, as the paragraph below says.
- "later": the agent runs `yesmerge upgrade --later`, and no session asks again for 7 days.
- "later <days>", such as "later 30": the agent runs `yesmerge upgrade --later <days>`, and no session
  asks for that number of days.

A plugin of Anthropic's directory updates itself, ahead of the program. While it needs a newer
program, each session that you open offers that release, without "later", because a command of the
plugin can fail until the upgrade.

`yesmerge upgrade <the version>` installs nothing when the program is that release or a newer one. It
keeps each add-on of the tool. While it installs, it holds the lock of `yesmerge service install`,
pauses the scheduled jobs and holds the install marker `installing` beside the database. While the
marker stands, the plugin's guard holds each call until the install ends, and then judges the call.
Every other hook of the plugin does nothing while the marker stands. A marker older than 10 minutes
counts no more: the guard then judges the call, and logs the marker once at ERROR in the hook log,
for the runner's health step. When `yesmerge standards install` or a probe of the new release fails, the upgrade installs
the release before again. Each upgrade appends its outcome to the hook log.

On native Windows, a running process of YesMerge holds the files of the tool, so
`yesmerge upgrade <the version>` first checks that uv can run the release, and then registers the
one-time task `\YesMerge\upgrade` of the Task Scheduler. At your next Windows sign-in, the task runs
the new release from uv's cache. It stops the jobs of YesMerge, waits until no process of the tool
runs for 5 seconds in a row, installs the release, and starts the jobs again. A session that you open
in that minute sees waiting or failed calls until the install ends. Until the sign-in, the first
session of each day reminds you that the upgrade waits, and no session offers another release. Say
"upgrade now" to install at once: the agent runs `yesmerge upgrade <the version> --now`, and the calls
of open sessions wait for about a minute. The next session that you open after the install tells
you its outcome once. When a process of the tool still runs after a wait of 300 seconds before the
install, the task installs nothing and runs again at the next sign-in. The task does the same when
another run, such as `yesmerge service install`, holds the lock `~/.local/state/.yesmerge-move.lock`
for 300 seconds. When the uv call fails after it removed part of the tool, the task waits again for
the processes of the tool, removes the tool and installs the release before again. When a process of
the tool still runs 300 seconds after such a failed call, the tool stays partial, the task ends, and
the next session tells you to repair the tool, as the paragraph on `Access is denied. (os error 5)`
below says. In a terminal that runs as administrator, `yesmerge upgrade <the version>` refuses,
because the task's own run could not delete a task of an administrator.

For a program from git, install a release by hand. `uv tool upgrade yesmerge` installs the newest
release.

On native Windows, stop every process of YesMerge before an upgrade by hand:

1. When the scheduled jobs are installed, run `yesmerge service uninstall`.
2. Wait until no other process of YesMerge runs. A worker of the runner can still run a review round,
   and the guard runs at each tool call of a Claude Code session. The tab *Details* of Task Manager
   shows such a process as a `python.exe` or a `pythonw.exe` whose column *Image path name* lies in
   `%APPDATA%\uv\tools\yesmerge\Scripts`.
3. `uv tool upgrade yesmerge`
4. When step 1 removed the jobs, install them again with
   `yesmerge service install <a folder of the project>`.

Windows lets no process delete the file of a running program, and each process of YesMerge runs a
program of the installed tool. An upgrade or a second `uv tool install` while such a process runs
removes part of the tool and stops with `Access is denied. (os error 5)`. `yesmerge` then no longer
runs, and `uv tool install --reinstall` refuses the broken install. `uv tool uninstall yesmerge` and
then `uv tool install --python 3.14 yesmerge` repair it.

The tool reports the version of the git tag `vX.Y.Z` that its build came from. A PR never edits the
version. A checkout on a release tag reports the tag's version. A checkout past the newest tag
reports a development version, such as `0.108.1.dev3+g1a2b3c4`.

The maintainer builds YesMerge in the public repository `yesmerge/yesmerge`. The module docstring of
`scripts/leak_check.py` says what the leak check of each commit refuses. The `deploy` command of
`scripts/release.py` tags each merge that changes `src/`, `pyproject.toml` or `plugin/` with the
next version, pushes the tag, and installs it on the maintainer's machine. The next version raises
the middle number of the newest tag by one and sets the last number to 0. Such a tag publishes
nothing while `CHANGELOG.md` has no section of its version.

The `deploy` command keeps each add-on that the machine's tool holds, when the add-on came from a git
URL. uv records the repository and the ref of each add-on in the file `uv-receipt.toml` of the tool's
folder, and `deploy` reads them there. An add-on whose ref is a branch comes at the newest commit of
the branch. To add the first add-on, run `uv tool install` once by hand, with one `--with` per add-on:

```bash
uv tool install --force --no-sources --exclude-newer "7 days" \
  --with "git+<the repository of the add-on>@<the ref>#subdirectory=<the folder of the add-on>" \
  "git+https://github.com/yesmerge/yesmerge@v$(yesmerge version)"
```

After a merge in the repository of an add-on, install the same release again with the newest commit
of each add-on. Run the command in the primary checkout:

```bash
uv run python scripts/release.py reinstall
```

When the new install fails a check, both commands go back to the release and the add-on commits that
were installed before. They keep the new release when it migrated the database, because the release
before refuses a newer database. When uv cannot fetch or build an add-on, both commands stop, and the
installed tool stays as it was.

A release on PyPI is a tag `vX.Y.Z` whose version has a section in `CHANGELOG.md`. The new version is
the version of the newest tag with its last number raised by one, because `deploy` never makes such a
tag. `docs/releasing.md` holds the steps of a release. The pushed tag starts the workflow
`.github/workflows/release.yml`. The workflow skips a tag whose version has no section in
`CHANGELOG.md`. Otherwise it builds the wheel and the source archive, installs the wheel and checks
its version against the tag. It then uploads both files to PyPI by trusted publishing, which needs no
stored token. It then creates the GitHub release with the version's section of `CHANGELOG.md` as its
notes. The workflow runs only in the public repository. When the next delivered PR changes no
file of the package, its delivery installs the release on the maintainer's machine.

The release step of the runner pass files the week's release issue, from Sunday 06:00, for each
project whose `yesmerge.toml` holds a `[release]` section and whose runner switch is on. The issue
has the label `release`, and its title reads `Weekly release of <the repository>, <the day>`. Its
body tells the worker to follow the document that `[release] steps` names, such as
`docs/releasing.md`. The step files at most one issue a week, as the vendor step does, and a failed
filing prints one line and tries again at the next pass. The step files in the project's own
repository, also when `[health] issue_repos` maps the project to another repository, because the
worker opens the release PR there. YesMerge's own `yesmerge.toml` holds the section.

The workflow also pushes the plugin of the release as one commit to the branch `plugin-directory`,
unless the branch holds a newer release.
Anthropic's plugin directory follows that branch, in the folder `plugin`. `scripts/directory_plugin.py`
writes the version of the tag into the manifest of that commit. The manifest on `main` and on the
branch `release` holds no version, so `claude plugin update` brings each new commit of the
marketplace's branch to a project that installed the plugin from the marketplace `yesmerge`. Before a
submission to the directory, check the plugin as the directory does:

```bash
folder=$(mktemp -d)
python3 scripts/directory_plugin.py v0.1.0 "$folder"
claude plugin validate "$folder/plugin" --strict --profile directory
```

`yesmerge standards install` writes the files of the release below the home folder.

- The three standards `cycle-standards.md`, `writing-standards.md` and `coding-standards.md` go into
  `~/.local/share/yesmerge/`.
- Each skill folder of the release goes into `~/.local/share/yesmerge/skills/`. When the PATH finds
  `codex`, one link in `~/.codex/skills/` points at the installed skill folder, and when the PATH
  finds `agy`, one link in `~/.gemini/skills/`. On Windows each link is a directory junction, which
  needs no Developer Mode. The Antigravity CLI `agy`, the reviewer of the vendor gemini, reads
  `~/.gemini/skills/`. The install prints one `skipped:` line for each CLI that the PATH does not
  find, and keeps the links that an earlier install wrote for it.

The old Claude Code parts are what the install wrote into `~/.claude/` before the plugin. The
install keeps them while a registered project does not load the plugin: its committed
`.claude/settings.json` does not enable `yesmerge@yesmerge`, or `claude plugin list --json` in its
primary checkout finds the plugin missing or not enabled. The install then prints one line
`old Claude Code parts kept: <the reason>` per such project. On native Windows and in WSL2, the
install keeps the old parts whatever the registered projects enable, and prints one such line that
names the platform. On native Windows without Git for Windows, Claude Code runs the plugin's guard
through PowerShell, so only the guard's exec-form entry runs there. No check has shown that a WSL2
session of the Desktop app runs the plugin's hooks. While `~/.claude/settings.json` holds the guard's
entry and the `MessageDisplay` entry, the plugin's hooks for the guard and the time stamp exit at once.
While the install keeps the old parts, it writes them:

- One link in `~/.claude/skills/` points at each installed skill folder.
- The hook `message_display_hook.sh` goes into `~/.local/share/yesmerge/hooks/`. It runs
  `yesmerge hook message-display`.
- One `MessageDisplay` entry in `~/.claude/settings.json` runs
  `sh "$HOME/.local/share/yesmerge/hooks/message_display_hook.sh"` in every session of every
  repository. The install keeps every other key of the file, and leaves the file as it is when an
  entry runs that exact command already. The install adds the entry beside a `MessageDisplay`
  command that differs from that exact command. When `~/.claude/settings.json` is a link, the
  install keeps the link and writes the file that the link points at.
- The guard's `PreToolUse` entry in `~/.claude/settings.json`, which the paragraph on the guard's
  entry below describes.
- The output style `~/.claude/output-styles/plain-writing.md` holds the writing standard.
- The output style `~/.claude/output-styles/yesmerge-standards.md` holds the three standards.
- The output style `~/.claude/output-styles/yesmerge-reader.md` holds the writing standard and the
  coding standard.

On macOS and Linux, once every registered project loads the plugin, the install removes each old part, and prints one
line per removed part. The install keeps one output style: the style of YesMerge that the key `outputStyle`
of `~/.claude/settings.json` names, such as `plain-writing`. A session outside a YesMerge project loads no
plugin, so it finds the style only in `~/.claude/output-styles/`. The install writes the file of this style
again at each run, also when the file is missing, and prints one line `output style kept: <the reason>`. When
another file of that folder holds a style of the same name, such as your own copy, the install writes no
file, and removes its own. A database that the install cannot read keeps the old parts. The settings
files of a Claude reviewer and a Claude challenger choose the plugin's output style
`yesmerge:yesmerge-reader`.

On every platform, the install also adds one `SessionStart` entry, one `Stop` entry and one `SessionEnd` entry
to `~/.claude/settings.json` when the file lacks them, and keeps the entries when it removes the old parts.
The entries run `yesmerge hook session-start`, `yesmerge hook stop` and `yesmerge hook session-end`, each by
the absolute path of `~/.local/bin/yesmerge`. A session that you open outside the repository, such as in
the parent folder of the checkout, loads no plugin of the project. The `SessionStart` entry gives such a
session the GitHub App, and the `Stop` entry judges its turn ends. Claude Code runs the `Stop` entry in every
session of the machine. The entry judges only a session in a registered project, and a session that holds or
held a lease.

The `SessionEnd` entry ends the lease of the session that ends. Claude Code gives all `SessionEnd` hooks
together 1.5 seconds, then cancels them. The timeout of a hook in a settings file raises that limit, and the
timeout of a plugin's hook does not. So the plugin's hook alone can be cancelled on a slow machine,
such as on native Windows, and the lease then stays open until the runner's next pass ends it.

A second run replaces each installed file and each link, and removes the installed folder and the
links of a skill that the release lacks. In each skills folder that it links, the
command refuses a path that exists and is not a link into `~/.local/share/yesmerge/`. Those folders
are `~/.claude/skills/` while the command keeps the old Claude Code parts, `~/.codex/skills/` when
the PATH finds `codex`, and `~/.gemini/skills/` when the PATH finds `agy`. The refusal names the path, and the command
writes nothing. The command
also refuses a `~/.claude/settings.json` that is not a JSON object of settings, and writes nothing. `--home FOLDER`
writes below `FOLDER` instead of the home folder. The `deploy` command of `scripts/release.py` runs
`yesmerge standards install` after the install of each release. The last line of the install names
`yesmerge doctor` as the next step.

`yesmerge doctor` prints a warning for each installed file that is missing or differs from the file
of the release. It prints a warning for each link of a skill that the install would write and that
does not point at the installed skill folder, such as a link of `codex` after you installed `codex`.
While the install keeps the old Claude Code parts, the doctor checks them too, and warns when
`~/.claude/settings.json` lacks that `MessageDisplay` entry. Once the old parts are gone, the doctor still
checks the output style that the install keeps. The doctor always warns for a missing
`SessionStart`, `Stop` or `SessionEnd` entry. The doctor names each
reviewer CLI that the PATH does not find, `codex` or `agy`. Such a missing CLI fails nothing in the
doctor, because round 1 then skips the run of that vendor.

`yesmerge doctor` runs `gh --version`, and exits 1 when gh is older than 2.94.0 or prints no
version, such as the `gh version DEV` of a build from source. Ubuntu 24.04 installs gh 2.45 from its
own package archive. Install a newer gh as [the install page of
gh](https://github.com/cli/cli#installation) says, such as from GitHub's own package archive. With a
gh of 2.94.0 or newer, the doctor runs `gh auth status`, and exits 1 when gh is not signed in to
GitHub. The doctor reads the file of `[usage] worker_environment_file`, and exits 1 when the file
cannot be read, such as a missing file or a file that is neither UTF-8 nor UTF-16. A file without
`CLAUDE_CODE_OAUTH_TOKEN` gets a warning and fails nothing, because the `[runner] environment_file`
of each project can hold the token. With a usable gh, the doctor prints the bot of the GitHub App of
each registered project's owner. It exits 1 when GitHub gives the App no token for exactly the
permissions of the section *A GitHub App for the agents*, or when the App does not reach the
project's repository. A project whose owner has no App gets a warning, because the agents then write
to it under your own gh sign-in. A line `GH_TOKEN=` in the file gets a warning that asks for its
removal. The doctor then prints `human_github_login` of the machine config, with the time of
`human_github_login_since` when the config sets one. The doctor exits 1 when `human_github_login` is
set while the owner of a registered project has no App, because the agents' comments there carry
your login. A machine config without `human_github_login` gets a warning and fails nothing. The
doctor never prints a token.

`yesmerge doctor` ends with the setup steps of the machine, in order, and `yesmerge doctor
--project` ends with the setup steps of the project. Each line of the list holds the state of the
step, `done` or `missing`, the part that the step sets up, the owner of the step and its command, or
the action when no one command takes the step. The owner is `the tool` for a step with one right
result, such as a file write. The owner is `Claude` for a step that needs a read of the machine or
of the project. The owner is `the human` for a sign-in, a secret or a choice of a preference. The
last line names the next step, the first step that is not done, or says that every step is done.
Take that step, and run the doctor again. The step of the machine for a project runs `yesmerge
doctor --project`. On a checkout without `yesmerge.toml`, `yesmerge doctor --project` prints only
that the file is missing and the setup steps, and exits 1. It also prints a warning there when it
cannot read the global config file of Claude Code, which records the trust of a folder.

### The archive of a finished session

At the end of a delivery that leaves you nothing to do, a session of the Claude app archives itself.
In auto mode, a classifier of Claude Code judges that call, and can deny it. The finished session then
stays open in the sidebar, and the app asks you whether Claude may archive it. To let the call pass,
add this rule to `~/.claude/settings.json`:

```json
{
  "autoMode": {
    "allow": [
      "$defaults",
      "Archiving the agent's own session after its PR is merged"
    ]
  }
}
```

Keep `"$defaults"` in the list, because a list without it drops the built-in rules of Claude Code. The
rule loosens the permission checks of each session on the machine, so only you add it, and
`yesmerge standards install` does not. For sessions in WSL2, add the rule to the file in the home
folder of WSL2. `yesmerge doctor` prints a warning while the file lacks exactly this rule, and the
warning fails nothing. When you never run the Claude app in auto mode, you can ignore the warning.

## Uninstall

`yesmerge uninstall` lists what YesMerge wrote on the machine, and changes nothing.
`yesmerge uninstall --yes` removes it, in this order:

1. The scheduled jobs, as `yesmerge service uninstall` removes them.
2. The marketplace `yesmerge` of Claude Code. The command first drops the key `yesmerge@yesmerge`
   from the `enabledPlugins` of each settings file that enabled the plugin, and the list names
   each such file. Claude Code drops the key only from the settings files of the folder in which
   the removal of the marketplace runs. Then `claude plugin marketplace remove yesmerge` uninstalls
   the plugin from every scope.
3. The plugin's folders `plugins/cache/yesmerge/` and `plugins/data/yesmerge-yesmerge/` of the
   Claude config folder, which the removal of the marketplace can leave. The Claude config folder is
   the folder of `CLAUDE_CONFIG_DIR`, or `~/.claude` without the variable.
4. The old Claude Code parts, and the `SessionStart`, the `Stop` and the `SessionEnd` entry of
   `~/.claude/settings.json`.
5. The links of the skills in `~/.codex/skills/` and `~/.gemini/skills/`.
6. `~/.local/share/yesmerge/`.
7. The worker settings file `yesmerge-worker-settings.json` in each folder below `.git/worktrees/`
   of each registered project. The runner writes the file for a worker, and the file holds the
   Claude token of the worker. Git removes the file with its worktree, so only the file of a
   worktree that stayed is left.

With `--purge`, the command also removes `~/.config/yesmerge/`, the lock file
`~/.local/state/.yesmerge-move.lock`, and last `~/.local/state/yesmerge/`, which holds the database
and the logs.

The command holds the runner's lock while it removes, and waits for a pass, a launch or a sweep that
holds the lock. It removes the state folder after it releases the lock, whose file lies in that folder. A failed removal stops the command, and the error names each removal that did not
run. A second run lists only what is left.

Last, the command prints each file of each registered project that names YesMerge, from
`yesmerge.toml`, `.claude/settings.json`, `CLAUDE.md` and `AGENTS.md`. Remove the parts of YesMerge
from each file by a commit of the project. Remove the whole file only when YesMerge wrote all of
it, because `yesmerge init` merges its templates into the project's own files. When you remove
`AGENTS.md`, also remove the line `@AGENTS.md` from `CLAUDE.md`, which the list leaves out. The
command then prints `run: uv tool uninstall yesmerge`, the command that removes the package. The
guard refuses `yesmerge uninstall --yes` in a session, so only you run the removal. An agent can
still show you the list.

`uv tool uninstall yesmerge` keeps two things of uv: the Python that uv fetched for the tool, about
70 MB in `~/.local/share/uv/python/`, and uv's download cache in `~/.cache/uv/`. Two lists find
that Python. `uv python list --only-installed --managed-python` lists each Python in that folder.
`uv tool list --show-python` names the Python of each tool, such as `[CPython 3.14.2]`. Before the
uninstall, the second list names the Python of `yesmerge`. A Python of the first list is free to
remove when the second list names it for no other tool and you did not install it yourself, such as
by `uv python install`. `uv python uninstall <its version>`, such as `uv python uninstall 3.14.2`,
removes it, and `uv cache clean` removes the cache.

## Try the sample project

The sample project is a small task list on SQLite. It shows one pass of the cycle without risk for
a real repository: a small fix merges alone with its evidence, and a schema migration waits for
your yes. You need `uv`, `git`, the GitHub CLI `gh` signed in, and Claude Code signed in. The sample
needs none of the scheduled jobs. It runs while `yesmerge doctor` warns, except when the doctor warns
that `~/.config/yesmerge/worker.env` holds no `CLAUDE_CODE_OAUTH_TOKEN`.

<img alt="A terminal recording of 20 seconds. The gate fails a PR with a schema migration, because it finds no yes. The command yesmerge approve records the yes, and the gate then passes. The command yesmerge deliver merges the PR." src="images/gate-recording.gif">

The recording shows the migration of the sample: the gate waits for the yes, and the delivery follows.

```bash
yesmerge sample create ~/tasklist
cd ~/tasklist
gh repo create tasklist --private --source . --push
yesmerge project add .
yesmerge sample issues
```

`yesmerge sample create` refuses a folder that exists. It writes the sample as a new git repository
with one commit, under your git identity. `yesmerge sample issues` files two backlog issues and
prints their numbers. The command refuses every project whose `yesmerge.toml` has a first line
other than the first line of a sample's `yesmerge.toml`. It skips an issue whose title GitHub lists among
the open issues. GitHub lists a new issue only after a delay, so a run right after another run can
file a second copy.

`yesmerge sample create <folder> --language go` writes the Go sample in place of the Python sample.
The Go sample is the same task list in Go, on a JSON data file. It needs Go 1.26 or newer, and
`uvx` for its coverage check. In its checkout, `yesmerge sample issues` files four scenario issues:

- a small fix, which merges at tier auto
- a migration of the data file that keeps no copy of the old file, which waits for your yes
- a count of the done tasks, which waits until the small fix merges, as its After line says
- a logo, a binary file, which waits for your yes

Turn on the runner switch and the backlog switch of the Go sample with
`yesmerge project set <the sample's repository> --runner on --backlog on`, as *The runner switch,
the backlog switch and the daily cap* says. Each runner pass then starts one of the four
issues, and you run no `yesmerge runner launch`. The runner passes run once
`yesmerge service install` installed the scheduled jobs, as *The launchd jobs* says. At each
delivery, `yesmerge deliver` pulls the merged code into the primary checkout, through
`[deliver] deploy` of the Go sample. So the command of "After the merge" of the migration runs the
merged code.

Accept the trust prompt of Claude Code in the sample's checkout, as *Set up a project* says. For
the Python sample, start one worker per issue, with the numbers that `yesmerge sample issues` printed:

```bash
cd ~/tasklist
claude                             # accept the trust prompt, then quit
yesmerge runner launch backlog/1
yesmerge runner launch backlog/2
```

When a launch prints `throttled` and the free memory, free memory on the machine, or lower the floor as
*The memory of a launch* says. While the first worker runs, you can also wait for its end. Then run the
launch again.

The worker of the small fix opens a PR at tier auto, records the tests and the reviews, and merges
the PR with `yesmerge deliver`. The worker of the schema migration opens a PR at tier human and
stops at the gate. `yesmerge board` shows the PR that waits for you. Read the PR, then run `claude`
in `~/tasklist` and type your yes, such as "yes, merge #4". The session records your words with
`yesmerge approve`, as *Approvals and holds* says, and merges the PR with `yesmerge deliver`.

Delete the GitHub repository with `gh repo delete tasklist` when you are done. The sign-in of `gh` needs
the scope `delete_repo` for it, which `gh auth refresh -s delete_repo` adds.

## Set up a project

[The setup guide](setup.md) gives the order of the steps of a new project, an existing project and a
clone on a second machine, and the questions that fill `yesmerge.toml`. This section gives the facts
of each step.

```bash
yesmerge init ~/dev/newproject             # writes yesmerge.toml, .claude/settings.json, CLAUDE.md, AGENTS.md
yesmerge doctor --project ~/dev/newproject # validates yesmerge.toml and prints every section
yesmerge project trial ~/dev/newproject  # runs the [setup] steps and the [checks] commands twice, as a worker does
yesmerge project add ~/dev/newproject
```

`project add` refuses a project whose `yesmerge.toml` is missing or invalid, or whose repository
`gh` cannot read. It creates `tier:auto`, `tier:human`, `backlog` and `direction` when one is
missing, sets each label's color and description, installs the plugin, then registers the project. A
second run changes nothing.

`project add` and `yesmerge doctor --project` print a warning while `yesmerge.toml` sets no `[checks]`,
because `yesmerge evidence run` refuses every PR of such a project. They also warn while
`.claude/settings.json` names another output style than `yesmerge:yesmerge-standards`, and while
`CLAUDE.md` imports no `AGENTS.md`. `project add` registers the project all the same.

The runner, the dashboard and the daily backup run as scheduled jobs. Neither the install nor
`project add` installs them. After the first `project add`, run `yesmerge service install <the project>` in a terminal of the
desktop session, as *The launchd jobs* says. Install them only on the one machine that runs the runner
of the project, and not on a clone of the project on a second machine.

The plugin `yesmerge@yesmerge` is the Claude Code plugin of `plugin/`, which carries the skills, the
output styles and the hooks. When Claude Code knows no marketplace `yesmerge` yet, `project add`
runs `claude plugin marketplace add` with the release tag of the installed program in
`[supervisor] home_repository` of the machine config, such as `yesmerge/yesmerge#v0.1220.1`. A tag
never moves, so the plugin stays at the release of the program. A machine
that knows the marketplace `yesmerge` keeps its source, such as the maintainer's marketplace of
`main`. `project add` then runs `claude plugin install yesmerge@yesmerge --scope project`. Both
commands run in the primary checkout. The install writes
`"enabledPlugins": {"yesmerge@yesmerge": true}` into the project's `.claude/settings.json`. Commit
that file, because a worker's worktree holds only committed files. `project add` prints a
reminder while the committed file does not enable the plugin. A branch made before that commit
lacks the key, so a launch on such a branch writes the key into the worktree's
`.claude/settings.local.json`. The launch fails when git does not ignore that file. When either `claude` command fails,
`project add` prints the command's error and registers no project. The `deploy` command of
`scripts/release.py` updates the plugin in each registered project whose committed settings enable
it.

When the program comes from PyPI, each session start compares the plugin with the program. While
the source of the marketplace `yesmerge` is not the program's release tag, or the plugin's
`program-version` names another version, the session start runs `yesmerge upgrade --pin` in the
background and tells you so. The pin removes the marketplace, adds it again at the program's tag,
and installs the plugin again at each scope where it was installed, such as in each project. It runs
in your home folder, so each project's `.claude/settings.json` keeps its key. The new plugin loads at
the next session or after `/reload-plugins`. A pin that stopped halfway resumes at the next session
start, from the upgrade state file `upgrade.json` beside the database. A program from git or from a
folder, such as the maintainer's, gets no pin.

Before the first worker of a new project, accept the trust prompt of Claude Code in the project's
primary checkout. The first worker starts at the first `yesmerge runner launch`, or at the first
runner pass after you turn on the project's runner switch with `yesmerge project set`.

```bash
cd <the primary checkout> && claude    # accept the trust prompt, then quit
```

When a worker's environment sets `CLAUDE_CONFIG_DIR`, run the command that `yesmerge doctor --project`
prints in place of this one, because that command sets the variable too.

Claude Code asks for trust per folder, and a worker cannot answer the prompt. Claude Code 2.1.353 takes
the trust of a git worktree from its primary checkout, and not from the worktrees folder. Without that
trust, each worker launch fails with "Workspace not trusted". The message names the folder of the
worktree, but the prompt to accept is the one of the primary checkout. Claude Code asks no trust
question in a folder below a trusted folder, so the trust of a folder above the primary checkout
counts too. `yesmerge doctor --project` names the trust as a missing setup step while the global
config file of Claude Code records the trust of neither. That file is `.claude.json` in the folder of
`CLAUDE_CONFIG_DIR` of a worker's environment, or `~/.claude.json` without the variable. The worker
environment file of the machine and the project's `[runner] environment_file` can set the variable.

The worktrees folder is `[project] worktrees_root` of `yesmerge.toml`. When the project leaves the key
out, the folder is `<the primary checkout>-worktrees` beside the primary checkout, such as
`~/dev/newproject-worktrees`.

Run `yesmerge project worktrees-entry <the primary checkout>` in a terminal of your own. The command
adds the worktrees folder to `permissions.additionalDirectories` of `~/.claude/settings.json`, and
keeps every other key of the file. Claude Code keeps a `cd` only inside the folder in which the
session started and the additional directories. So without the entry, a `cd` into a worktree does
not hold in a session that you open in the primary checkout. The entry lets each session on the
machine write into the folder, so the command refuses to run inside a Claude session.
`yesmerge doctor --project` prints a warning while the entry is missing. The doctor and the command
also accept an entry of `.claude/settings.json` or `.claude/settings.local.json` of the primary
checkout, and an entry for a folder above the worktrees folder.

A `[checks]` table needs all three keys `precommit`, `tests` and `coverage`. `project add`
refuses a table without `coverage` with "checks.coverage: Field required". `tests` needs a command.
A project without a lint or a coverage command sets `precommit` or `coverage` to `"none"`, in lower
case. With `precommit = "none"`, `yesmerge evidence run` records `precommit` as passed without a
run, and `yesmerge deliver` runs only the tests on the merge result. With `coverage = "none"`, the
gate demands no changed-line coverage, and `[checks] min_changed_line_coverage` has no effect. So a
PR with untested lines can merge at tier auto. `yesmerge doctor --project` prints a warning for each
`"none"`. `yesmerge
evidence run` reads the changed-line coverage only from the line `Coverage: <n>%` that diff-cover
prints, or from its line "No lines with coverage information in this diff.". So keep diff-cover as
the `coverage` command in every language. Let the `tests` command write a coverage report that
diff-cover reads, such as a Cobertura, a Clover or a JaCoCo XML file. A Go project writes the
Cobertura file with gocover-cobertura, as the Go sample does:

```toml
[checks]
precommit = 'test -z "$(gofmt -l .)" && go vet ./...'
tests     = "go test -coverprofile=cover.out ./... && go run github.com/boumenot/gocover-cobertura@v1.6.0 < cover.out > coverage.xml"
coverage  = "uvx diff-cover coverage.xml --compare-branch=origin/main"
```

Add each report file that the `tests` command writes to `.gitignore`, such as `cover.out` and
`coverage.xml` of the Go commands. `evidence run`
refuses a checkout that holds an untracked file that git does not ignore.

diff-cover skips each changed file that the coverage report leaves out. So a PR that adds a source
file without a test can pass `[checks] min_changed_line_coverage`, and merge at tier auto. Let the
report list each source file, also a file that no test loads. pytest-cov lists such a file in each
package that `--cov=<the package>` names. Node's test runner lists only the files that a test
loads. So in a project that Node's test runner tests, add a test that loads each source file, such
as this `test/sources.test.ts` of a TypeScript project:

```ts
import assert from "node:assert/strict";
import { readdirSync } from "node:fs";
import { test } from "node:test";

const SOURCES = new URL("../src/", import.meta.url);

test("each source file loads", async () => {
  const names = readdirSync(SOURCES, { recursive: true, encoding: "utf8" })
    .filter((name) => name.endsWith(".ts"));
  assert.notEqual(names.length, 0);
  for (const name of names) {
    await import(new URL(name, SOURCES).href);
  }
});
```

The report then lists a source file without a test, with the lines of its functions uncovered.
Node writes the report as an lcov file, which diff-cover reads:

```toml
[checks]
precommit = "npm run lint"
tests     = "node --experimental-strip-types --test --experimental-test-coverage --test-reporter=spec --test-reporter=lcov --test-reporter-destination=stdout --test-reporter-destination=lcov.info test/*.test.ts"
coverage  = "uvx diff-cover lcov.info --compare-branch=origin/main"
```

`yesmerge project trial <the project>` is the readiness trial. It tests whether a worker can run the
project's commands. The trial creates a new worktree at the default branch of `origin`, and runs
each `[setup]` step and each `[checks]` command there in two rounds, in the environment of a worker.
Round 1 runs the `[setup]` steps, then the `[checks]` commands. Round 2 runs the `[checks]` commands
again in the same worktree, as a worker's rerun of the checks does, without the `[setup]` steps
before them. So a `[setup]` step that removes what the tests left behind hides no test that fails
on its second run. Round 2 then runs the `[setup]` steps again, as a new launch of a worker runs
them in the worktree of its branch. The checks of a round run only after each `[setup]` step of
round 1 passed. A `[checks]` command of `"none"` does not run. The tests hold the machine's test
slot. After a failed command, no later command of the round runs, as in `yesmerge evidence run`.
The `[setup]` steps of round 2 run also after a failed check, as a new launch does. After the
checks of each round, and after the `[setup]` steps of round 2, the trial fails while the worktree
holds a file that git does not ignore, such as a `coverage.xml` of the tests. `yesmerge evidence run`
refuses such a checkout. Each
`[checks]` command gets the time of `[deliver.merge_result] timeout`, 30 minutes by default. The
trial prints the run time of each command, each failure with the end of its output, and each command
that passed in one round and failed in the other, such as a command with a flaky test. It also
prints the time and the disk size of a new worktree: the seconds of git, the seconds of the
`[setup]` steps of round 1, and the size of the worktree after them. The trial judges each command
by its exit status alone, because YesMerge reads no test runner of any language. It stores its
result in `yesmerge-trial.json` of the primary checkout's git folder, and exits 1 when a command
failed or did not run. `yesmerge doctor --project` names the trial as a missing setup step until a
stored trial passed with the current commands of `[setup]` and `[checks]`. So a change of such a
command needs a new trial.

After the two rounds, the trial runs the coverage probe. The probe tests whether the coverage report
lists a new source file that no test loads, as the paragraph "diff-cover skips each changed file"
above asks. The probe picks the suffix `.py`, `.ts` or `.js` that the most tracked files outside
`[project] test_paths` have. It writes the file `yesmerge_coverage_probe` with that suffix into the
folder that holds the most such files, and stages it. Then it runs the `tests` command and the
`coverage` command, and reads the output of `coverage`. A `Coverage: <n>%` line shows that the
report lists the file. diff-cover's line "No lines with coverage information in this diff." shows
that the report leaves the file out, and the trial prints a warning. The probe changes no exit
status of the trial. It does not run after a failed command of the rounds, with a `coverage` of
`"none"`, or without a tracked file of the three suffixes. To clear the warning, let the report list
each source file, as that paragraph says, and run the trial again. `yesmerge doctor --project`
repeats the warning while the stored trial passed and found the file left out. The doctor also warns
while the stored trial passed with a `coverage` command and without the probe, such as a trial that
ran before the probe existed.

`[checks] ci_jobs` names the GitHub Actions jobs that must end green at a PR's head, such as
`ci_jobs = ["tests"]`. The gate's check `ci_jobs` refuses the merge while such a job has no run at
the head, or has a run that is queued, running, skipped or failed. A job that runs only in some
repositories, such as a job with `if: github.repository_owner == 'yesmerge'`, ends skipped in every
other repository. So name such a job only in a repository where the job runs.

In an existing project, `init` merges each template into the file that exists, and keeps the
file's own text:

- `.claude/settings.json` gains each key of the template that it lacks, such as the plugin and the
  output style. A key that the file sets to its own value keeps that value, and `init` prints a
  warning with the template's value.
- `AGENTS.md` gets the template above its own text, unless the file already names a `.md` file
  below `~/.local/share/yesmerge/`, such as a standard of an older reading list.
- `CLAUDE.md` gets the line `@AGENTS.md` above its own text, unless the file holds the line or is a
  link to `AGENTS.md`.
- `yesmerge.toml` stays as it is.

The `AGENTS.md` it writes names the three installed
standards `~/.local/share/yesmerge/cycle-standards.md`, `~/.local/share/yesmerge/writing-standards.md`
and `~/.local/share/yesmerge/coding-standards.md`, which `yesmerge standards install` writes. A
session without the output style reads the files because `AGENTS.md` tells it to. A session whose
task names its own reading list reads that list instead: the prompt of every reviewer, challenger,
inventor and judge names the writing and the coding standards. Only Claude Code runs the development
cycle. A Codex or an Antigravity session whose task names no reading list stops, because
`AGENTS.md` tells it to. `AGENTS.md` also holds a placeholder for the path of the
project's list of building blocks, which Claude replaces. `yesmerge doctor --project` warns while
the placeholder stands, and when a line above the placeholder's paragraph differs from the template.
The `CLAUDE.md` it writes imports `AGENTS.md`. The `.claude/settings.json` it writes enables the
plugin `yesmerge@yesmerge`, holds no hook, and sets the plugin's output style
`yesmerge:yesmerge-standards`. So a Claude Code session starts with the three standards and needs no
import from outside the project. The tool reads `yesmerge.toml` only from the
project's primary checkout. The machine's own settings live in `~/.config/yesmerge/config.toml`,
which you edit, and which an agent changes only with `yesmerge config set`, as *A change of the
machine config* below says. The list price of each model lives in
`src/yesmerge/domain/model_prices.py`, so a price change is a release of YesMerge.

### A change of the machine config

`yesmerge config set <key> <value>` changes one key of `~/.config/yesmerge/config.toml`, such as
`yesmerge config set usage.weeks_kept 8`. The key is a dotted TOML key, with quotes around a part
such as `acme/widget`: `yesmerge config set 'health.issue_repos."acme/widget"' acme/reports`. The
value is a TOML value, such as `4`, `true` or `'["code", "-n"]'`. Any other text is a string.

The command checks the changed file before it replaces the old one, so a refused key or value leaves
the file as it was. Every comment and every other line stays. The file from before the newest change
is `config.toml.backup` in the same folder. After the change, the command sends you a notice of the
class Watch with the old value, the new value and the path of the backup. A change stands also when
its notice fails.

An agent sets a key without your yes, except the keys that decide whose word counts as yours, what
waits for your yes or how strict the guard is:

- `guard_mode`
- `human_github_login` and `human_github_login_since`
- `tiers.human`, with each switch and each own item below it
- `usage.worker_environment_file`, the file whose writes the guard refuses

Inside a Claude session, the command changes one of these keys only with
`--quote "<your whole message>"`, which it checks as `yesmerge approve` checks a quote. In your own
terminal, the command asks for no quote.

## Who approves what

A PR at tier auto merges without you when every check of the gate passes. A PR at tier human waits
for your yes. The tier-human list decides the tier: a PR that matches an item at `human` goes to
tier human. The agent writes the tier in the tier line, the first line of the PR body, which at tier
human quotes the words of the item that decided it. A yes on an issue is your yes on a GitHub issue,
which can cover the PRs of the issue, as *A yes on an issue* below says. `yesmerge doctor --project .`
prints the list of the project, one line per item, with the item's value, the file that set the
value, and what a yes on an issue does with the item.

### The first week

`yesmerge init` writes this line under `[tiers]` of a new `yesmerge.toml`:

```toml
approve_every_pr = true  # every PR waits for your yes; remove this line after the first week
```

While the line stands, every PR waits for your yes on the PR, also a PR at tier auto. A yes on an
issue then covers no PR. The agent still writes the real tier line, and the approval request of a
tier-auto PR says that the PR would merge without you under the other settings. Remove the line
once you trust the tiers of the project.

### The switches

Items 1 to 11 are built in. Each item with a switch takes `human` or `auto`, and starts at `human`.
Set a switch for every project in `[tiers.human]` of `~/.config/yesmerge/config.toml`. Set a switch
for one project in `[tiers.human]` of its `yesmerge.toml`, which wins over the machine's file.

| Item | Key |
|---|---|
| 1, "significant changes in the UI" | `ui_changes` |
| 2, "LLM prompts and model choices" | `llm_prompts` |
| 3, "spend" | `spend` |
| 4, "a design spec that meets a condition of the stop for the human at stage B" | `design_specs` |
| 5, "schema migrations, backfills and other one-off writes to production data" | `migrations` |
| 6, "destructive or irreversible operations" | `destructive_operations` |
| 7, "the value of a secret sent to a new place" | `secrets` |
| 11, "a binary file" | `binary_files` |

```toml
[tiers.human]
ui_changes = "auto"
binary_files = "auto"
```

- Items 8, 9 and 10 have no switch, and stay at `human`. `[guard] protected_paths` and
  `[review] coding_standards` set the files of item 8, "the process documents".
- One trigger of item 10 has a switch, `contradictions`. When a PR of another session makes the
  opposite choice on a decision of the PR, the agent runs
  `yesmerge challenge pr --signal contradiction`. The answers `keep this choice` and
  `take the other choice` demote a tier-auto PR on the trigger `contradiction`. At
  `contradictions = "auto"`, these two answers keep the tier. The command then posts the
  contradiction on the PR, and the agent writes it under **Decisions I made** in the PR body. The
  answer `ask the human` moves the PR to tier human at both values. `yesmerge doctor --project .`
  prints the value of the switch, and the triggers of
  item 10 that have no switch.
- `yesmerge doctor --project .` prints a warning while item 6 or item 7 is at `auto`, because no PR
  then waits for you on a destructive operation or on a secret.
- A PR that changes `[tiers.human]` or `[tiers] approve_every_pr` of `yesmerge.toml` waits for your
  yes, under item 8. An agent changes `[tiers.human]` of the machine's file only with your yes, as
  *A change of the machine config* says.

### Own items

An own item adds a stop to the list. Number your own items from 12, and use each number in one
file only: `yesmerge doctor` refuses a number that both files define. An own item holds `words`,
`paths` or both:

```toml
[tiers.human.own.12]
paths = ["src/billing/"]

[tiers.human.own.13]
words = "a change of the terms that a customer reads"

[tiers.human.own.14]
words = "a change to the tax rules"
paths = ["src/tax/"]
```

- **Paths only**: the gate stops every tier-auto PR that changes a file under one of the paths. The
  tier line quotes words that YesMerge builds from the paths, such as "a change under src/billing".
- **Words only**: the agent judges whether the PR matches the words. The gate cannot enforce such
  an item: a PR that matches the words merges at tier auto when the agent misjudges it.
- **Words and paths**: the gate stops every tier-auto PR that changes a file under the paths. The
  agent can lift that stop with a PR comment that starts with `[Claude] Own item 14 does not match:`
  and gives the reason. The reviewers check the reason.
- **Words**: write one sentence, without a quotation mark and without a punctuation mark at its
  end, because the tier line quotes the words.
- **Removal**: remove an own item only while no open PR quotes it, because the gate fails the tier
  line of such a PR.

An own item has no value. No key removes a stop from a built-in item, except the item's switch.

### A yes on an issue

`yesmerge approve --issue <issue> --quote <words>` records your yes on an issue. The yes covers the
PR of the issue and the PR of each issue below it. `yesmerge approve --help` lists the items that a
yes on an issue covers.

- A yes on an issue never covers item 4, item 9 or item 10. Each such PR needs your yes on the PR.
- A yes on an issue covers item 6 only with `--include-destructive`, and item 7 only with
  `--include-secrets`.
- A yes on an issue that covers one item or more covers every own item too.

### Recipes for the old exceptions

Before the switches, item 2 and item 5 each had exceptions that merged some PRs at tier auto. To
keep such an exception, set the item to `auto`, and add an own item with words for the rest:

```toml
[tiers.human]
llm_prompts = "auto"
migrations = "auto"

[tiers.human.own.12]
words = "an LLM prompt or a model choice, except a small change to a prompt and a prompt that a `.py` file holds"

[tiers.human.own.13]
words = "a migration, backfill or other one-off write to production data, except a schema migration that adds one column, adds or removes one index, or renames up to three columns"
```

The gate cannot enforce these own items, because they hold words only.

### Your own rules

The license of YesMerge allows every change to the standards and the skills. `yesmerge standards
install` overwrites the installed standards and skills at each update, so an edit of an installed
file is lost. Put the rules of a project in its `yesmerge.toml` and in its own instruction files,
such as its `AGENTS.md`, its `CLAUDE.md` and the file that `[review] coding_standards` names.

## The hooks

The plugin `yesmerge@yesmerge` runs five hooks in each session of a project that enables it, each
through its launcher `plugin/hooks/yesmerge-hook`. The launcher runs the `yesmerge` that `PATH` finds,
else `~/.local/bin/yesmerge`, so a session started without `~/.local/bin` on `PATH` runs the hooks
too. When neither place holds the program in a project that chose YesMerge, the launcher refuses each call
that the guard would judge. A project chose YesMerge when the session's folder, the folder in which the
session started, or a folder above one of the two holds `yesmerge.toml`. In every other project, only the
`SessionStart` hook then prints the missing program, because a plugin that a user installed from Anthropic's
plugin directory is on in every project. The `PreToolUse` hook runs the guard, as *The guard* says. The `Stop` hook runs
`yesmerge hook stop --plugin`, which ends the session's lease when the turn's last message ends with the line
`GATE: done` and the hook allows the end, and judges the turn-end line as the next paragraph says. The `SessionStart` hook runs
`yesmerge hook session-start --plugin`. In a repository whose owner has a GitHub App on this machine, the hook
appends `GH_CONFIG_DIR` of the App's `gh` settings folder and the git settings that push with its token to the
file that Claude Code names in `CLAUDE_ENV_FILE`, with an `unset` of a `GH_TOKEN` that the session holds. So the
session posts and pushes as the App, as the section *A GitHub App for the agents* says. The hook then renews the
token. A session can also start in a folder without such a repository, such as the parent folder of the checkout.
The hook then writes shell lines that Claude Code runs before each Bash command. The lines pick the App by the
repository of the shell's folder, and pick it again after each `cd`. A `gh` call that names a repository in its
arguments, such as with `--repo`, gets the App of that repository's owner. The lines change nothing for a repository
of an owner without an App. A `git -C <the checkout> push` from a folder outside the repository still signs in as
you. The hook writes
nothing on a machine without an App, and nothing in a session that already runs with the App, such as a worker.
When Claude Code names no such file, or the hook cannot write it, the hook
prints one line into the session's context: the session's `gh` calls then sign in as you, and the agent posts
only through `yesmerge` commands. The `SessionEnd` hook runs
`yesmerge hook session-end --plugin`, which ends the lease of the session that ends. The `MessageDisplay` hook
runs `yesmerge hook message-display --plugin`, which puts the local time on a line of its own above
each message that the human sees in an interactive session. It stamps no reply of `claude -p` or of an
Agent SDK. A failed run of `yesmerge hook message-display` shows the message without the time.

A project that does not enable the plugin yet runs the `Stop` and the `SessionEnd` hook from its own
`.claude/settings.json`, by the path `~/.local/bin/yesmerge`. Its `Stop` hook passes
`--gate-checks`, which `yesmerge hook stop` accepts and ignores. The `MessageDisplay` entry that
`yesmerge standards install` adds to `~/.claude/settings.json` stamps the messages of every
repository.

Until every registered project loads the plugin, `~/.claude/settings.json` keeps the guard's entry
and the `MessageDisplay` entry, so that a project without the plugin keeps its guard. In a project
with the plugin, the plugin's hooks then step aside. Once every registered project loads the plugin,
`yesmerge standards install`, which each deploy runs, removes both entries, and the plugin's hooks
judge. A session that runs during the removal reads the hooks of the user settings file again before
its next tool call, as a check with Claude Code 2.1.348 showed on 2026-12-16. So from that call on,
only the plugin's guard judges the session's calls. The user settings file of a session is
`settings.json` of the folder that `CLAUDE_CONFIG_DIR` names, or `~/.claude/settings.json` without the
variable.

- While the session's user settings file holds the guard's entry and `~/.local/bin/yesmerge` exists,
  the plugin's guard hook exits 0 at once, and the entry alone judges each call. A guard that runs
  twice on one call would spend a confirmation on its first run and refuse the repeat on its second.
- While the file holds the `MessageDisplay` entry, the plugin's `message-display` hook prints
  nothing, so each message shows one time.
- While the file holds the `SessionStart`, the `Stop` or the `SessionEnd` entry and
  `~/.local/bin/yesmerge` exists, the plugin's hook of that event exits 0 at once. A session of the
  project loads the plugin and the user settings file both, and Claude Code runs the two hooks of one event at the same time. Two
  `session-end` runs would race to end one lease, and two `stop` runs would refuse one turn end
  twice.

`yesmerge hook session-start` and `yesmerge hook session-end` exit 0. A hook step that fails appends the error to the month's
`hooks-<year>-<month>.jsonl` in the `logs` folder beside the database,
`~/.local/state/yesmerge/logs/` for the real one.

`yesmerge hook stop` also judges the turn-end line, the last non-blank line of the turn's
last message, which must be one of
`GATE: approval [#<pr>](https://github.com/<owner>/<repo>/pull/<pr>)`, `GATE: decision`, `GATE: hold`,
`GATE: reply`, `GATE: waiting <the job that still runs>` and `GATE: done`. The hook exits 2 to refuse the end of the turn, and Claude
Code then hands the refusal to the model. The hook also accepts the approval line without the link,
`GATE: approval #<pr>`, and YesMerge records and shows both as `GATE: approval #<pr>`.

- The hook refuses a turn end once. Claude Code marks with `stop_hook_active` a turn end that went
  on after a refusal. The hook refuses such a turn end only for an arrived yes, as the rule on
  `GATE: approval #<pr>` below says. The hook logs every other such turn end as `would-block` when
  a rule below would refuse it, and as `allow` otherwise.
- A message that is only `GATE: approval #<pr>` or only `GATE: decision` is refused in every mode,
  because the human would get nothing to read.
- A turn at `GATE: approval #<pr>` is refused in every mode when the PR's newest approval row is
  the human's yes at the commit of the session's folder. Such a yes arrived while the session wrote
  its approval request, and the refusal sends the session to the delivery of the PR. The refused
  turn sends no notice. The hook refuses an arrived yes once per turn, also after a refusal for
  another reason earlier in the turn. The hook reads the turn's earlier refusals from the stop log,
  and refuses nothing when that read fails.
- A turn at `GATE: done` gets the same refusal when the open work item of the session's branch has
  a PR, no open or merged delivery, and the human's yes at the commit of the session's folder. A
  delivery that closed before its merge counts as none. An example is a
  worker that leaves its approved PR to the session of the yes after `yesmerge deliver` in that
  session left the delivery to the worker.
- In blocking mode, a turn without a turn-end line is refused, and so is a `GATE: waiting` turn
  with no job under the session's process. A job is what the wedge rule counts as one, with the project's
  `[runner] job_command_markers`. Advisory mode logs both as `would-block` and lets the turn end.
- `YESMERGE_STOP_HOOK_MODE` sets the mode for one launch, else `stop_hook_mode` of the machine
  config, else advisory. An unknown value means off, and off checks and logs nothing.
- Every turn end adds one line to the month's `stop-<year>-<month>.jsonl`.
- A turn that ends at `GATE: approval #<pr>` or `GATE: decision` sends the notice of
  the item `pr:<n>`, or of the session's decision key.
- `GATE: done` ends the session's open lease in every mode, off included, unless the hook refuses
  the turn end. A later step that fails goes to the hook log and leaves the exit status as the
  verdict set it.

Install a release that has the `hook` command before a project's settings file runs the hooks.
An older release exits 2 on the unknown command, and an exit 2 from a `Stop` hook keeps the turn
going.

## The guard

`yesmerge hook guard` is the `PreToolUse` hook that judges each Bash, Monitor and file-write tool
call before the call runs. It reads the hook input from standard input and finds the
registered project whose primary checkout or worktrees folder holds the call's folder. In a folder
of no registered project it exits 0 at once. Otherwise it judges the call with the rules of
`yesmerge.domain.guard`, the `[guard]` table of the project's `yesmerge.toml` and the lease rule.
The guard protects against a command that a session writes by mistake. A command spelled to pass
the guard passes it.

On Windows the Bash tool runs Git Bash, and the guard reads `git.exe` as `git` and `/c/Users` as
`C:\Users`. The guard reads only bash, so it refuses each call of Claude Code's PowerShell tool in a
registered project. The `.claude/settings.json` that `init` writes sets
`CLAUDE_CODE_USE_POWERSHELL_TOOL` to `0`, which turns that tool off.

The guard gives each call one of three verdicts: allow, warn or refuse. The strongest verdict of
the call's rules decides.

- A refusal exits 2 and prints `REFUSED (<rule>): <reason>`, what goes wrong and the usual route,
  in both modes of `guard_mode` of the machine config. A refusal prints no code, and no session
  lifts it. Its last line says that only the human runs the command, in a terminal or with `!` in
  an interactive session. A confirmed warning of the same call lifts no refusal.
- In blocking mode a warning exits 2 and prints `WARNING (<rule>): <reason>`, what goes wrong, the
  usual route and a code. `yesmerge confirm <code> --reason "<why>"` records the session's reason,
  and the guard then lets the same call of the same session run once, within 10 minutes of the
  warning. One confirmation covers every warning of the call. A simple command that holds the word
  `--help` gets no warning.
- In advisory mode a warning is logged and the call runs.
- When the guard fails while it reads or judges a call, it logs the rule `guard-error` with the
  verdict allow and the error, and exits 0. The guard prints one line that names the error and
  `yesmerge hook guard --dry-run`, as the context that Claude Code shows the session and on
  standard error. The health monitor files the new kinds of failure of a pass in one issue, as *The
  health monitor* says.
- A command that the guard cannot split into words runs, and the guard logs the rule
  `guard-unread` with the verdict allow.

A verdict that names a rule goes to `guard-<year>-<month>.jsonl` in the `logs` folder. `--dry-run`
prints the verdict as JSON, writes nothing and exits 0.

The log line and the row of a warning keep the first 200 characters of the command, and a report
of an add-on can copy the excerpt into a file. So list
each flag of a private value, such as `--name`, in `[guard] masked_flags`. The guard then keeps
`--name [masked]` in place of the flag's value. A value that holds a command substitution, such as
`$(cat name.txt)`, is masked to the end of the command.

The production rules of `[guard.production]` judge a command by its effect:

- The guard refuses a command whose effect nothing undoes: `docker volume rm`, `docker volume
  prune` and `docker system prune`, and `dropdb` or `DROP DATABASE` of the production database of
  `production.database`. The rule `guard-state` refuses the deletion of a folder of
  `[guard.state] paths` or of YesMerge's own state. It also refuses a write of the database folder,
  of the installed tool, of the machine config and of the file of `[usage] worker_environment_file`.
  An agent changes a key of the machine config with `yesmerge config set`.
  The rule `machine-config-folder` warns on a write or a deletion of any other file of
  `~/.config/yesmerge`, such as `notices.env`.
- The guard warns on a command that writes production, from any checkout. Such a command runs
  under an assignment of `production.environment`, runs `psql` to the production database as a
  role outside `production.read_only_roles`, or applies the production migration of
  `production.migrate`. A writing run of the production migration runs without a warning from the
  primary checkout while the project's open delivery that owes the migration authorises its
  apply, the check that `yesmerge deliver` makes.
- A production read gets none of these warnings. A production read is a command that starts with
  the words of an entry of `production.read_commands`, such as `shop-app probe`. List only
  a command whose run changes no production data, such as a booking or a backfill. A notice that
  the command's login writes for the human, and the post of that notice, is no such change.
- The guard allows every other command, a restart or a kill of a production service among them.

A `yesmerge.toml` that still names
`production.allowed_commands`, `production.warned_commands` or `production.markers` loads with a
warning, and the guard ignores the key. The next release refuses the three keys.

The lease rule judges a file write or a git write into a branch whose open lease another session
holds. The write runs when that session is at rest or gone, and the lease moves to the writer that
holds no other lease. A session is at rest when `claude agents --json` shows it outside a turn and
running no job. The guard tells the writer in a note that the session reads. A write into the
branch of a holder in a turn gets the warning `lease-held`. `yesmerge takeover <branch> --reason
<text>` ends the holder's lease and opens one for the calling session. It stops a background holder
that runs, leaves an interactive holder at rest running, and refuses an interactive holder in a
turn.

The guard's entry is one `PreToolUse` entry in `~/.claude/settings.json`, which
`yesmerge standards install` writes while it keeps the old Claude Code parts. The install keeps every
other key of the file. The entry runs `~/.local/bin/yesmerge hook guard` by
its absolute path. Claude Code refuses a call only on the exit status 2, so a missing or crashing
tool lets the call run. The entry matches the Bash, Monitor and file-write tools, and on Windows the
PowerShell tool too. On Windows the entry takes Claude Code's exec form, with `command` set to
`~/.local/bin/yesmerge.exe` and `args` set to `["hook", "guard"]`, so the guard runs with no shell,
also where Claude Code would run a hook through PowerShell. When the file holds
the entry already with another matcher or another command, the install rewrites the entry's matcher
and the guard's command and prints `rewrote the guard entry in <file> to run <command> on <matcher>`.
A second run prints `the guard entry is present`. The install refuses to set the matcher of an
entry that also holds another hook, because the matcher would change the calls that hook runs on.
The install removes the entry with the other old parts. While the install keeps the old parts,
`yesmerge doctor` prints whether the file holds the entry, whether the entry runs the
installed tool, and whether the entry has the matcher that the install writes. A runner launch and a
pass refuse to start a worker while `~/.claude/settings.json` holds the guard's entry and fails one of
the other two checks, and the refusal names the same problem as the doctor's line. Once the file
holds no guard entry, a launch runs `claude plugin list --json` in the worker's worktree after stage
A. The launch refuses to start the worker when the plugin is not in the plugin cache, or when the
worktree's settings do not enable it, because no guard would judge the worker's calls.

`yesmerge doctor` prints whether the plugin is in the plugin cache. `yesmerge doctor --project` and
`yesmerge standards install` warn for a project whose committed `.claude/settings.json` enables the
plugin while `claude plugin list --json` in its primary checkout finds the plugin missing or not
enabled.

## The backup, the logs and the read-only query

`yesmerge backup` writes a copy of the database into the `backups` folder beside it,
`~/.local/state/yesmerge/backups/` for the real one, then removes the oldest copies past the
newest 7. SQLite writes the copy with `VACUUM INTO`, so a write in progress never reaches the
copy half done. The name of each copy holds its time in UTC.

`yesmerge backup --to <file>` writes the copy to a new file instead, such as a copy on which an agent
tries a change, and leaves the `backups` folder and the logs as they are. The command refuses a file
that exists. It works whether or not another process has the database open. The `sqlite3 -readonly`
of macOS cannot open the database after the last connection closed and removed the `-wal` file.

Every log is one file per month in the `logs` folder beside the database,
`<log>-<year>-<month>.jsonl`. Each line is one JSON object whose `at` field holds its time in UTC.

`yesmerge sql --readonly "<query>"` runs one SQL statement and prints the column names, then one
line per row with the values separated by tabs. SQLite refuses every write through the
connection. The values print as the database stores them, so a time prints in UTC. A backslash,
a tab and a newline inside a value print as `\\`, `\t` and `\n`.

A Claude reviewer run and a Claude run of the direction check may read the logs, run
`yesmerge sql --readonly`, read the git history and search the web. A Codex run reads the logs,
but its sandbox refuses the database. A blind run starts with the
environment variable `YESMERGE_HIDDEN_TABLES`, and `yesmerge sql` then refuses each read of the
tables that the variable names. A reviewer run hides `review_findings`. An inventor and the judge
of the designs hide `challenges`, `failed_challenge_runs`, `judged_reports`, `ranked_entries`,
`ranked_entry_reports` and `ranked_choices`, so that the judge reads no model name of a report in
the database.

## The launchd jobs

`yesmerge service install <project>` writes three launchd jobs into `~/Library/LaunchAgents` and
loads them. Run it from a terminal of the desktop login session, not over SSH. `com.yesmerge.backup`
runs `yesmerge backup` every day at 03:00 local time. `com.yesmerge.dashboard` runs `yesmerge dashboard serve` from its load on, and launchd starts it
again whenever it exits. `com.yesmerge.runner` runs `yesmerge runner pass` every 300 seconds. While
`scripts/release.py` installs a release and starts the jobs again, `service install` and
`service uninstall` wait up to `call_timeout_seconds` of the machine config, and then exit 1. One
pass covers each registered project whose runner switch is on, in the order of their
repository names, and a refusal about the machine ends the launches of every later project. Before
its launches, a pass stops each background worker of the runner that is between turns and whose last
turn-end line is `GATE: decision`, `GATE: hold`, `GATE: done`, or `GATE: approval #<n>` while PR n
wants a yes, or that has no turn-end line. The pass stops the worker once 30 minutes have passed
since the last record of its transcript and since the last progress of its job. The next launch of
that branch resumes the stopped session. A launch takes over the runner's worker at rest at any other
turn-end line, and at `GATE: done` before the 30 minutes pass. A launch also takes over the worker at
rest at `GATE: decision` or `GATE: approval #<n>` once `yesmerge answer` recorded your answer on the
branch's issue or PR, when you said the answered message after that turn end. Your answer to an earlier
stop answers no later stop. No answer ends `GATE: hold`.
After its launches, a pass runs the supervisor step, as *The supervisor step* says. A pass of this
job writes the heartbeat that *The runner watchdog* reads. Each job runs in the project's primary
checkout, with a PATH that finds `yesmerge`, `git`, `gh`, `claude` and `uv`. Each job writes its
output to `<job>.out.log` and `<job>.err.log` in the `logs` folder. The install refuses a project
that is not registered, and a program the PATH does not find. Before it loads a job, the install
unloads the job of the same label and waits until launchd drops the label.

On Linux and WSL2, systemd runs the jobs of your user after a restart, before any login, only while
the lingering of your user is on. `service install` reads the lingering with `loginctl show-user`
before it loads a job, and turns it on with `loginctl enable-linger` when your user may. Otherwise
the command loads the jobs and prints `sudo loginctl enable-linger <your user>`. Run that command in
a terminal of your own. When your user has no login session and the lingering is off, systemd runs
no user manager for your user. The install then stops before it loads a job, and prints the same
command. Run it, then run `service install` again.

`yesmerge service uninstall` unloads every job and removes their files. With `--folder <folder>`,
either command writes or removes the files in that folder and loads or unloads nothing.

In WSL2, WSL stops the distribution seconds after the last `wsl.exe` call into it ends, and the jobs
of systemd stop with it. So in WSL2 `service install` also registers the task
`\YesMerge\wsl-<the distribution>` in the Task Scheduler of Windows, and starts it at once. The task
runs `wsl.exe --distribution <the distribution> --exec sleep infinity` in a console without a window.
It starts at each sign-in of your Windows user, and again within 300 seconds after its process ends,
such as after `wsl --shutdown`. As on native Windows, the task runs only while you are signed in to
Windows. `service uninstall` deletes the task and ends its `wsl.exe`, so that WSL can stop the
distribution again. `--folder` leaves the task out.

## The dashboard

`yesmerge dashboard serve [--port <n>]` serves the dashboard on 127.0.0.1, on port 8010 by default,
until the process stops. The command refuses a port that another process holds, and names the port.
Only this command loads the web libraries, so the other commands and the hooks start fast. The
command also runs the runner watchdog of *The runner watchdog*.

The server keeps each computed view 30 seconds, and a request answers from the kept view at once.
A request that finds the view older starts a new build in the background, and an open board page
shows the new board when the build ends. The server starts to build the board and the chart of the
Usage tab as soon as it starts. Only a request that comes before that build ends waits
for a build. Read GitHub now starts a build that reads
GitHub again, and answers at once. A backlog action reads the backlog again from GitHub and puts it
in the kept board, so the action waits for GitHub but not for a build. The views ask the `origin`
remote for its default branch at most once per the board's maximum age. Read GitHub now asks again.

The Tasks tab, `/board`, lists one row per piece of work: a sub-issue of a plan or a backlog issue
together with its `backlog/<n>` branch and its PR, or a PR on no backlog issue that is open or whose delivery is open. A row shows its ID, its title with its
plan or its backlog under it, its status, the open rows that it depends on, the count of unfinished
rows that wait on it, its PR with a raised hand when the PR is at tier human, and its last activity. An add-on can add a
column after the PR, such as the strips of agent blocks of the add-on `insights`. The status is a short label, such as
Approve, Your step, Running, Blocked, Waits or Done, with one line of detail. A task whose PR merged
reads `Merged ·` and what is left while its delivery is open:

| Status | Group | What is left |
|---|---|---|
| Merged · delivering | Running | the deploy and its checks, or the commands of the section "After the merge", which the session runs |
| Merged · your step | Needs you | a command of that section |
| Merged · your decision | Needs you | your answer to the worker's question |
| Merged · delivery failed | Needs you, or Running while a session works on it | the step at which the delivery stopped |
| Merged · checking | Waiting, or Running while a session works on it | the production check |

The hover of the detail of such a row adds the commands, the start of the wait and the issues that the
task holds back. An issue that waits for the task names what is left too, such as `waits for #125:
merged, needs your step`. A parent issue reads Waits, `9 of 10 sub-issues done`, with each of its
sub-issues whose delivery is open.

A status that waits for the
human is a button that opens the row's session in Claude Code, or the row's PR or issue on GitHub
when the row has no session. While another interactive session works in the branch's worktree, the button that opens the
row's session opens nothing and stops no worker. The page then names that other session, with its
Remote Control link when it has one, so that you answer there. The button of the detail that opens the
session does the same. The button of Your step opens a new Claude Code session on the issue in the
project's primary checkout instead, as Run in a Claude session of the row's menu does. Claude first reads the
issue in the background. Within about 10 seconds, the session opens in the Claude app, and Claude's
first message ends with your first step. When Claude needs longer or fails, the Claude app opens a
session without a first message. The app then asks you to confirm the folder and fills in the message,
and you press Enter to send it. After your answer, Claude takes each part of the step that it can take,
guides you through each other part, and closes the issue when every part is done. When `yesmerge answer` recorded your answer on the row's issue or PR
after the worker's last turn and after the start of each lease that a worker's session took, the
row reads Look, `you answered it in another session`, in place of the worker's ask. Its button then
opens the session where you answered. A worker that starts after the answer reads the answer, so
the row then shows that worker again. A launch that failed before its worker started changes
nothing.

The head of the columns and the heading of the section in view stay at the top of the window while you
scroll. A row's ID links to its issue or its PR on GitHub. A click on a number of the column "depends
on" scrolls to the row of that number and marks the row for a moment. The click first expands a
collapsed section that holds the row. When the filters hide the row, the page offers to clear them. A
number of a plan's parent issue scrolls to the plan's section when the list shows that section. Every
other number that no row shows links to GitHub.

A click on a row opens its detail in a row under it,
across the table: the title, the status, then the other sections.
A second click on the row closes the detail. A card of the graph opens the detail beside the graph.

The rows sit in five groups by their next step: Needs you, Running, Up next, Waiting and Done. Needs
you lists first the row that unblocks the most rows, then the row that has waited longest. An issue
with the label `human-action` reads Your step there. While its After line names an open item, the issue
reads Waits or Blocked in Waiting instead. The Group by switch shows a section per plan and one backlog
section per project instead. A plan is a parent issue with its sub-issues. The page shows the plan of each
open parent issue, also when every sub-issue closed. A sub-issue waits for the siblings that its After line names. A plan's section names its critical path and its
bottleneck, hides its merged rows behind a Show merged button, and starts collapsed once every
sub-issue has merged. The View switch draws the open rows as a graph instead: one band per plan and
one band for the backlogs of every project, with an arrow from each row to each row that waits on it,
and a bold border and a bold arrow on a plan's critical path. Each section and each band collapses,
and Collapse all and Expand all act on every one of them. A chip above the list shows the rows of one group, and the Tasks
tab carries the count of the rows that need the human. Hide until it changes, in a row's menu
and in its detail pane, takes a row out of Needs you until the row's ask changes. The bulk bar works
on the checked backlog issues: Start now, Mark my step done, which closes an issue as completed,
Hold, which adds the label `hold`, and Drop with a reason.

The Usage tab, `/usage`, shows the current week, the week of the newest Claude sample. When that
week has reset and no sample has come since, the tab moves on by whole weeks to the week that holds
now. Without a sample, the tab has no week to chart. The `history_days` key of the machine config
sets the window of `yesmerge history` only.

The Week list in the tab's header opens the current week or one of the `weeks_kept` minus one weeks
before it. The list offers an earlier week only when that week holds a Claude sample. The address
carries the week as `?week=<n>`, where 0 is the current week and −1 the week before. A week that the
list does not offer answers 404. A closed week is a week whose reset has passed. The chart of a
closed week has no projection and no line of now.

The Usage tab shows the usage panel, which covers the whole machine. The tab carries the chosen
project only to its links to the other tabs. The panel charts the week's percentage against the
launch limit, and extends the pace of the last six hours to the reset. The Claude readings are whole
percents, so a reading of 13 within an hour after a reading of 12 puts the Claude line at 12.5.
Between the readings, the line follows the list price of the tokens that Claude Code recorded on
this machine. The tokens explain a rise only up to their worth at the week's own rate, which is the
week's rise divided by the list price of its recorded tokens. The rest of the rise, such as the
usage of a chat on a phone, runs in a straight line. Where no reading came for over an hour, and
after the newest reading, the line is an estimate, which the chart draws faint and dashed. The Codex
and Gemini lines run straight from reading to reading. The launch limit is the lower of the pace
line and 100 minus the reserve, less the launch margin of the pacing rule. A launch is refused once
the week's percentage passes the limit. The chart dates each local day under the plot and prints
the day's rise of the week's percentage above it. A dotted line marks now. Under the dates, a green diamond on the first lane,
`merged`, marks the pull request of each work item that merged in the week. A lane for each cause under it shows how
long that cause blocked launches. The legend says what each lane means. Each mark names its time and
its reason when the pointer rests on it.

A click on a date under the plot opens the chart of that day, at `?day=<YYYY-MM-DD>` beside the
week. The chart of a day shows the day's part of the week, with a tick every hour and an hour label
every 3 hours. The chart of a day has one panel per vendor, Claude on top, then Codex, then Gemini.
The panels share one axis of time, so a moment lies at the same place in each. Each panel shows only
the range of percentages that its vendor's lines reach that day, and at least 5 points. Codex
and Gemini have no panel on a day that their lines do not reach. The Claude panel always shows, and
on a day after the Claude line it shows the projection. The launch limit and the even pace show in the Claude
panel when they cross its range. Otherwise a note over the panel says where they lie. The projection
leaves the panel at its top when it passes the day's range. The links over the chart, and the ← and → keys, step to the day before
and the day after. A step past the first or the last day of the week opens the week beside it when
the Week list offers that week. The parts under the chart show the day, and the header says so. A day
that the picked week does not touch answers 404.

A drag across the chart picks a period for the parts under the chart. An add-on fills the part
under the chart, the page slot `usage.below_chart`, such as with the tables of the add-on
`insights`. Without an add-on, the tab shows the chart only.

The detail pane of a Tasks row whose work item has a review run shows the review summary of stage E.
The History tab of the add-on `insights` shows the same summary. The summary shows one square per finding, coloured by its
triage decision: fixed, escalated, rejected at gate 1, or declined at gate 2 or 3. A ring marks a finding that scored
7 or more, and a click on a square opens the finding's comment. A table lists each reviewer run
with its round, the reviewed head, its model, status, minutes and count of findings. One line per round after round 1 of the
newest cycle of stage E names the rule of the round policy that started the round, or says that no
stored rule did.

The Reviews tab, `/reviews`, shows the stage-E reviews of the four newest report weeks, each from
Sunday to Saturday, for the chosen project or for every project. A row of chips sets the category
of every panel of the tab, and the address carries the category as `?category=<category>`. The
categories are code, test code, instruction documents, design documents and other prose, and the
chip of code holds test code too. A finding counts in the category of its file, and a merged PR in
each category of the files that its merge commit brought. Five tiles show the cost of stage E per
merged PR, the cost per serious finding, the accepted share, the share of PRs with a second round
and the escapes per 100 merged PRs. Each tile shows the four weeks together and a line of the four
weeks. A cost tile leaves out a week that lacks the usage rows of a PR, and says so. A hollow point
on the line of escapes marks a week whose report fell due less than 14 days ago. An add-on can show more panels under the
tiles. The tab keeps its view 4 minutes, and a project whose `yesmerge.toml` or merge commits cannot be read shows its error at the
top of the tab.

The server reads the PR titles through GitHub copies at most the board's
maximum age old. A read of GitHub that fails prints its error at the top of the page, and the rows
stay.

## The board and the inbox

Both commands act on the project whose repository holds the current folder, except
`yesmerge inbox --all` and `yesmerge inbox open`. They read the database, the session list,
the process table and the transcripts, and read GitHub through copies at most the board's maximum
age old.

- `yesmerge board` prints the board of each parent issue's plan that has an unfinished sub-issue.
  Then it prints the rows on no plan: the open PRs, each other branch whose worker stopped at
  `GATE: decision` before it opened a PR, and each PR whose delivery is still open after the merge.
  A row names the sub-issue or the PR, its title, its tier, its state, its PR, how long the state
  has lasted and how many open sub-issues wait on it. A throttled launch note follows the state. An approved row, a waiting row and a row that cannot start
  carry their detail on the next line. Each plan ends with its critical path and its bottleneck.
  A task whose PR merged is `done` once its delivery and its issue closed. While its delivery is open,
  its state names what is left, and the next line describes it:
  - `merged · delivering`: the deploy and its checks run, or the session runs the commands of the
    section "After the merge".
  - `merged · your step`: a command of that section waits, and no session works on it.
  - `merged · your decision`: the worker stopped at `GATE: decision` after the merge.
  - `merged · delivery failed`: the delivery stopped before its probes passed.
  - `merged · checking`: only the production check is left. When a backlog issue holds the check, the
    next line names the issue. It adds the time before which the issue's worker does not start, when the
    issue gives one.
- `yesmerge board <n>` prints the board of the plan of parent issue n.
- `yesmerge inbox` prints each item that waits for the human, one line each: a PR that waits for the human's yes, a PR without a tier, a tier-auto PR
  that stopped moving, and a branch whose worker stopped at `GATE: decision`, also after the merge of
  its PR while the delivery is open. When you answered
  such an item in another session, as the Tasks tab reads the answer, its line says that it waits
  in the session where you answered. The command then
  prints the PRs approved and not delivered. It then prints what
  `yesmerge awaiting` prints, and exits with its exit code. Last, it prints the number of the
  project's guard confirmations of the last 24 hours, the line of the guard's failures, and the
  number of rows that the list of keeps of the direction check gained in the last 24 hours. Each
  of the three lines is absent while its count is 0.
- `yesmerge inbox --json` prints as JSON each task of the dashboard's group Needs you, in that
  group's order: the task that unblocks the most rows first, then the longest wait. The tasks are
  the same rows as on the dashboard, except for two inputs. After a failed read, the command lists
  the project's problem with no tasks, where the dashboard keeps the board of an earlier read. The
  command also shows no status of a Start now, which only the dashboard's server runs.
  `yesmerge inbox --all --json` lists the tasks of every registered project. Each task holds the
  dashboard's row, its task id, its primary checkout, its session, its whole ask and the Remote
  Control link of the session. It also holds the live interactive session that works in its
  worktree, as `yesmerge runner launch` finds it, the calling session among them, with that
  session's Remote Control link. The task id is `<repository>#<number>` of the row's issue, else of
  its PR, and `<repository>:<branch>` for a row with neither. The whole ask is the text that tells
  the human what the task asks:
  - `Approve the spec` and `Approve the implementation`: the worker's last response when its turn
    ended with `GATE: approval #<pr>` of the task's PR, and otherwise the body of the PR.
  - `Decide a demoted PR`: the reason of the branch's newest tier change, then the body of the PR.
  - `Decide`: the worker's response that asks the decision.
  - `Look` and `Merged · delivery failed`: the row's detail, then the worker's last response.
  - `Your step`: the body of the issue.
  - `Merged · your step`: the row's detail, then each command of the section "After the merge".
  - A merged row with an item, such as the ask of a later PR of its branch: the row's detail first.
    Each command of "After the merge" follows only when the row reads `Merged · your step`. Then
    comes the text of each item by the bullets above, the higher-ranked first. The text of a `Look`
    item leaves out the row's detail, and two items with the same text show it once. Every command
    shows, in its order. The items take the place of the worker's last response of
    `Merged · delivery failed`.

  The JSON lists under `problems` each board read, each read of a PR body, each read of a session
  file and a read of the session list or the process table that failed, with its project. A failed read of one task leaves that part of the task
  empty, and keeps the task. Each problem has a `kind`: `board` for a failed board read, which can
  leave out a waiting task, and `task` for every other failed read, which keeps every task. The
  command still exits 0. The command refuses `--all` without
  `--json` or `--tree`.
- `yesmerge inbox --tree` prints the same tasks as markdown, short enough for a phone:
  each project, its plans, and the tasks of each plan, numbered in one sequence. A project and a plan
  stand where their first task stands in the order of the JSON. A line shows the task's number or
  branch, its title, its status, whether you hold it, how many tasks wait for it, and a link to its
  session when the session has Remote Control. The problems follow the tree.
  `yesmerge inbox --all --tree` lists the tasks of every registered project.
- `yesmerge inbox open <task>` opens the session of one task of any registered project. `<task>` is
  the task id that `yesmerge inbox --json` prints. The command opens the task's own session,
  also after you answered the task in another session. The dashboard opens that other session then.
  On macOS, the command opens the session in the Claude app. On every other platform, it prints
  `claude --resume <id>`, which you run in a terminal. Before that, the command stops a live background
  worker of the session, because the app cannot resume a session whose worker lives. It stops a worker
  in the middle of a turn or of a job only with `--interrupt`. While another interactive session works in
  the task's worktree, the command refuses the task, stops nothing, and names that session with its
  Remote Control link. When that session runs the command itself, the refusal says to answer the task
  there. The command refuses a task without a
  session, and names the address of the task's PR or issue. When the app does not open, the command
  exits 1 and names the `claude --resume` command.

The skill `/yesmerge:needs-me` shows the same tasks in a Claude session. Ask "what needs me" in a
session of a project that enables the plugin, also from your phone when the session has Remote
Control. The session shows the tree of `yesmerge inbox --all --tree`. Reply with the number of a task,
and the skill opens the task's own session on the computer, turns on Remote Control for it, and gives
you its link, so that you can answer on the phone. The skill connects a session only in a session of
the Claude desktop app, and the app can ask you to approve the connection. Say that a step of
yours is done, and the skill closes its issue.

The last turn-end line of a work item comes from the transcript of the session of its newest lease
that has a session. The row of a sub-issue whose branch carries two PRs shows the PR whose delivery
is open, else the open PR, else the newest merged PR, else the newest PR. A row on no plan shows the
open delivery of its branch in place of a later open PR too. The command refuses a cycle of After
lines, a worktree list it cannot read, and a folder of no registered project.

## The override list

`yesmerge confirmations` prints the override list: each warning of the guard that a session
confirmed in the last 7 days, newest first, of every project whatever the current folder. A
confirmation shows its time, its project, the branch of its lease, its session, the rules that
warned, the start of the call and the reason the session gave. `--days` sets the window, and
`--project <owner/name>` lists one project. No row records whether the human read the row.
`yesmerge sql --readonly` reads the table `guard_confirmations` for any other question.

## Launch notes

A launch note says why the runner did not start a branch: `throttled`, `failed` or `capped`. Each
`yesmerge note` command acts on the project whose repository holds the current folder.

- `yesmerge note put <branch> --kind <kind> --reason <text>` writes the branch's note. A note that
  replaces an older one keeps the time of the first refusal. The command refuses to replace a
  capped note with another kind.
- `yesmerge note settle <branch>` removes a throttled or failed note, and keeps a capped one.
- `yesmerge note clear <branch> --reason <text> [--quote <words>] [--said-at <time>]` removes a
  note of any kind, and appends the note with the reason and the quoted words to the month's
  `cleared-<year>-<month>.jsonl` in the `logs` folder. Only the human clears a capped note while
  the branch's work is unfinished. Inside a Claude session the command runs only with a quote that
  passes the quote check of `yesmerge approve`.
- A refusal of `yesmerge runner launch` on a capped note prints both forms of `yesmerge note clear`.
  The human types the first form. An agent runs the second form, with `--quote`, inside a Claude
  session after the human's message.
- A runner pass clears a capped note once the newest work item of the branch closed as completed
  or resolved after the note.
- `yesmerge note show <branch>` prints the branch's note, and `yesmerge note list` prints every
  note of the project. With `--json`, `show` prints `null` for a branch without a note.

`settle` and `clear` also delete the notice clock of the item `launch:<branch>`, so the
next refusal of the branch gets its notice at once.

### The memory of a launch

A launch needs an amount of free memory, the floor. Each running worker adds the memory that the worker
can still grow by until its peak. `yesmerge runner launch` and the runner refuse a launch with less free
memory, such as with `backlog/1 is throttled: 2.3 GB free, needs 3.0 GB`, and write a throttled note. Run
the launch again when the memory is free. Two keys of the machine config set the two amounts, in GB:

| Key | Default | Meaning |
|---|---|---|
| `memory_floor_gb` | 3.0 | the free memory that a launch leaves beside the running workers |
| `worker_peak_gb` | 1.5 | the memory that one worker with its reviewers grows to |

On a machine that never has 3 GB free, lower the floor, such as with
`yesmerge config set memory_floor_gb 1.0`. With too low a floor, the system can end a worker that
runs out of memory.

### The runner switch, the backlog switch and the daily cap

Three values of a project live on the machine, in the project's row of YesMerge's database, and in
no file of the repository:

- The runner switch: while it is on, the runner pass covers the project, and `yesmerge complete`
  hands off to the runner. It starts off.
- The backlog switch: while it is on, each runner pass starts one backlog issue of the project. It
  starts off.
- The daily cap: the most new backlog and tier-auto work items that the runner starts in one local
  day. It starts at 30.

`yesmerge project set <owner/name>` changes the values that its flags name, and prints every value
of the project:

- `--runner on` or `--runner off` turns the runner switch on or off.
- `--backlog on` or `--backlog off` turns the backlog switch on or off.
- `--cap <n>` sets the daily cap, a whole number from 0 to 9999.

For example, `yesmerge project set acme/widget --backlog off` keeps the runner on its open PRs and
starts no new backlog issue. `yesmerge project list` prints the three values of each project.

The bar "daily start cap" of each project on the dashboard shows the cap, and a click on the limit
of the bar edits the cap. While the runner switch or the backlog switch is off, the bar names it
under its track, such as "runner: off".

`yesmerge project add` writes the row with the starting values, so a teammate who registers a
project starts no runner. A project registered before this release held the three values in
`[runner] enabled`, `[runner] backlog_auto_start` and `[tiers] auto_daily_cap` of its
`yesmerge.toml`. The first read of the project's row carries those values into the row, and keeps a
cap that the human chose on the dashboard before. From then on YesMerge reads the three values only
from the row, so delete the three keys from the file.

The runner starts at most the daily cap of new backlog and tier-auto work items of a project in one
local day. A start counts when the runner opened the work item's
first lease since local midnight, the item is on a backlog branch or its intake tier is auto, and
the item opened a PR or is still open. A work item that closed without a PR, such as a worker that
found the issue already fixed or waiting for another item, gives its place back. A start from the
dashboard's Start now is a runner launch, so it counts and the cap refuses it too. A session that
the human opens with `yesmerge work start` counts toward no cap. Once the cap is reached, a launch
refuses every new backlog work item but an urgent one, and writes a throttled note that names the
next local midnight. A pass then passes over every backlog issue but an urgent one. A relaunch of a
work item that is already open passes the cap. The next launch after midnight settles the note.

## Usage pacing

The sampler records how much of the weekly budget of the Claude subscription is spent. A sample is
the `rate_limit_event` line that one turn of `claude -p` prints with `--output-format stream-json`.
The turn runs on `limits_turn_model`, asks for one word, gets no tool, loads no settings file and
saves no session. YesMerge loads the environment of a worker, which holds the
`CLAUDE_CODE_OAUTH_TOKEN` of the file that `worker_environment_file` names. YesMerge hands the
environment to the Claude CLI, which signs in the turn. YesMerge calls no Anthropic URL. On 2026-12-09 one turn on `claude-haiku-5-5` cost
0.00065 dollars of list price and took 2 seconds.

Each headless run of YesMerge on a Claude model, such as a reviewer run, a challenger or a session
of a rule test, prints with `--output-format stream-json --verbose` too. The sign-in check of the
agent CLIs prints in the text format and gives no reading. After the run, YesMerge writes the sample
of the run's newest `rate_limit_event` line, at the time when the run started, as the sampler
writes its own. A run without the line, or with a line that YesMerge cannot read, writes no row.
Two runs can start in one microsecond, such as the two Claude reviewer runs of a round. Then the
run that ends first writes its row, and the other run writes none. The
report of a Claude challenger is the text of its `result` line. A Claude reviewer run hands in its
findings in its findings file, and YesMerge reads the `result` text only for the end of a failed
run. The shortest gap below counts from the time of the row, so a long run spares no turn.

A sample holds the weekly percentage, the weekly reset and the start of the week, one week before
the reset. A sample also holds the five-hour percentage and the five-hour reset when the event
carries the five-hour window. The event carries no five-hour window while the five hours are
unused. A sample holds no Fable percentage, because no field of the event is known to give it. A
turn that cannot start, runs past `call_timeout_seconds` or fails before the event stores a failed
row of kind `network`. An event that the sampler cannot read stores a failed row of kind
`invalid_answer`. A turn that ends without the event stores no row. The rows of the usage endpoint,
which the sampler called until December 2026, also carry the kinds `keychain`, `token_expired` and
`rate_limited`.

- `yesmerge usage sample` starts one turn, writes the sample or the failed row, and prunes the
  usage tables. The command prints the row that it wrote. The command starts no turn while the
  newest row is younger than 240 seconds, and prints the age of that row instead.
- A failed row of kind `network`, `rate_limited` or `token_expired` starts a wait. The sampler
  starts no turn for 300 seconds, the interval of the runner's passes, after one such failed row.
  The sampler waits two intervals after two such failed rows in a row, and four intervals after
  three or more. The sampler adds the 240 seconds to the wait. A sample ends the wait. A failed
  row of another kind does not join the wait.
- `yesmerge usage show` prints, for each vendor, the newest sample, the start and the reset of its
  week, its age, and the newest failed row after it.
- A pass of the runner takes a sample once, before its first launch, after the pass has read the
  board of a project with a branch that waits. A pass with no branch that waits starts no turn.
  The pass then reports a stale sample or a stored `rate_limited` refusal. A dry run takes no sample. A failed
  turn never fails the pass.

The Codex reader records the limits of Codex, OpenAI's coding agent. The reader starts
`codex app-server`, the program that the Codex documentation describes at
https://learn.chatgpt.com/docs/app-server, and sends it the request `account/rateLimits/read`. The
server answers with the limits that the ChatGPT usage page shows, and starts no turn.

- Each pass runs the reader once, after the sweep of the leases. The reader keeps the shortest gap and the wait
  of the sampler, with the rows of vendor `codex`. A pass without the internet skips the reader.
- An answer of the limit `codex` with a five-hour window and a one-week window gives a sample of
  vendor `codex`, taken at the time of the read.
- A server that cannot start, exits or times out before its answer, or answers with an error gives
  a failed row of kind `command_failed`, which joins the wait. An answer that the reader cannot
  read gives a failed row of kind `invalid_answer`.
- After a failed row, the reader reads the session files under `~/.codex/sessions` as the fallback.
  Each Codex turn writes a `token_count` line into its session file, and the line carries the same
  limits. The reader reads the session files modified since the newest row of vendor `codex` before
  the read, or in the last 24 hours while no such row exists. The reader takes the newest
  `token_count` line whose limit is not `premium`. A line of the limit `codex` with a five-hour
  window and a one-week window gives a sample at the time of the line. Any other line gives a
  failed row of kind `invalid_answer`. The reader writes the row of the line only when the line is newer than
  the newest row of vendor `codex` before the read.
- A dry run reads nothing. A failure of the reader never fails the pass.

The Gemini reader records the limits of the Google plan that `agy`, the Antigravity CLI, runs on.
The plan gives each group of models a week of its own, such as "Gemini 4 Argon" and "Gemini Models".
The command `agy usage --json` prints the share that remains of each limit,
starts no conversation and spends no token.

- Each pass runs the reader once, after the Codex reader. The reader keeps the shortest gap and the
  wait of the sampler, with the rows of vendor `gemini`.
- The reader writes one sample of vendor `gemini` per group of models, each with the name of its
  group. A group's week starts one week before its reset. A group without a five-hour limit has no
  five-hour percentage.
- A run of `agy` that cannot start, times out, exits with an error or reports a status other than
  `SUCCESS` gives a failed row of kind `command_failed`, which joins the wait. An answer that the
  reader cannot read gives a failed row of kind `invalid_answer`. A dry run reads nothing. A
  failure of the reader never fails the pass.
- `yesmerge usage show` prints the newest sample of each group, and the usage chart draws one line
  per group whose week's percentage is above 0 in the week.

The tailer stores the tokens of each response that the Claude CLI wrote to a transcript under
`~/.claude/projects`, the transcripts of subagents included. The tailer reads only the lines that
a transcript gained since the last read, and keeps one row for each message id. A response that a
resumed session copied into a second transcript counts once, for the session of the transcript
that was created first. The first read of a transcript skips the records older than the start of
the current week. The tailer reads nothing while no Claude sample names that start.

- `yesmerge usage attribute` reads each transcript that grew, each in its own transaction, and
  prints how many transcripts and how many response records it read. The command prints each
  transcript that it could not read, and goes on with the others.
- Each pass of the runner runs the tailer once, after the Gemini reader. A dry run reads no
  transcript. A failed read never fails the pass.

A session's role is `review` when a Claude review run names the session as its reviewer, `worker`
when a lease of the runner names the session, and `human` otherwise. The tokens of a response
belong to the work item of the session's review run. Without a review run, the tokens belong to
the item of the session's lease at the response's time. Without such a lease, the tokens belong to
the item open at that time of the branch whose worktree folder holds the response's folder.

The phase of a response names the part of the cycle that spent its tokens. A design item is a work
item whose pull request adds or changes a file in `[project] specs_dir` and changes no code and no
test code. A workflow file and `yesmerge.toml` count as code. The rule reads the stored copy of the
pull request's files. A response of a review session is in `design review` for a design item and in
`review` otherwise. Any other response of a work item takes the first phase below whose start its
time reached.

1. `delivery` from the merge of the item's delivery until that delivery closed.
2. `unassigned` after the merged delivery closed.
3. `design fixes` for a design item from its first review run, and `design` before that.
4. `fixes` from the item's first review run.
5. `verification` from the item's first passing `tests` evidence.
6. `implementation` from the item's first lease.
7. `unassigned` before the first lease, and for a response outside any work item.

The pacing rule decides whether a launch may start. Every figure of the rule is a percentage of the
whole weekly budget. The rule reads the newest Claude sample. The sample is stale when no sample
exists, when the newest sample is older than `stale_sample_minutes`, and from the weekly reset until
the first sample of the new week. The rule runs five checks in order and reports the first check
that refuses. On a stale sample only the check `rate_limited` runs. When it passes, the launch goes
on unpaced, and the pace bar and the usage panel name the stale reason.

1. `rate_limited` refuses while a failed row of the kind `rate_limited` follows the newest Claude
   sample, because such a row says that the subscription's limit is spent. The next sample lifts
   the refusal.
2. `room` refuses when the allowance is smaller than the launch margin, 0.2 week-percent. The
   reserve is `reserve_share` of the part of the week that remains. The allowance is 100 minus the
   weekly percentage, minus the reserve.
3. `pace` refuses when the weekly percentage plus the launch margin is more than the pace line. The
   pace line is `burst_multiple` times the even pace, at most 100. The even pace is 100 times the
   hours since the start of the week, divided by 168.
4. `five_hour` refuses at or above `five_hour_ceiling`, until the five-hour reset of the sample.
5. `fable` refuses a launch on a `claude-fable` model at or above `scoped_ceiling` of the Fable
   percentage.

The pacing rule reads no exchange rate. The Usage tables of the add-on `insights` read it. The
exchange rate turns the tokens of a response into a percentage of the week. A response's dollars
are its tokens at the list prices of `src/yesmerge/domain/model_prices.py`. The rate of a response
reads the 24 hours that end at the end of the response's UTC hour. The Fable pool is half the
weekly limit, so the Fable models have a rate of their own. The Fable rate is half the rise of the
Fable percentage over those hours, divided by the dollars of the Fable responses in those hours.
The general rate is the rise of the weekly percentage minus half the rise of the Fable percentage,
divided by the dollars of every other response in those hours. No rate exists while the oldest sample is less than 24 hours old,
when the hours hold no dollars, or when the percentage did not rise. A response without a rate
counts as zero.

Every launch runs the rule after the memory check and before the launch claims the branch. A
refusal writes a throttled note on the branch whose retry time is the next pass. A refusal of
`fable` refuses that branch only. Every other refusal ends the launches of the pass, as a refusal
of the memory check does. The launch settles a throttled note only when the memory check and the
rule both pass.

- `yesmerge usage allowance --json` prints the rule's answer for a launch on the workers' default
  model: the sample, the reserve, the allowance, the pace line and the refusal or null.
  `--model <id>` names another model. The command writes nothing.

A launch block is one stretch of time during which one cause refused launches. The causes are
`worker_cap`, `memory`, `relaunch_cap`, `sign_in` and the five checks of the rule. A block of the
cause `stale` refuses nothing, and records a stretch in which the launches went on unpaced. The first refusal of a
cause opens a block. A block of `relaunch_cap` or `fable` names its project and branch, and every
other block holds for the machine. At the end of each pass, the pass ends each open block whose cause
refused no launch in that pass, at the start of that pass. A dry run opens and ends no block.

Four tables hold the usage of the machine. `usage_samples` holds the samples and the failed rows
of each vendor, `claude`, `codex` or `gemini`. A sample of `gemini` names its group of models in the
column `model_group`. Every read of the table names its vendor, so a Codex row never stands in for
a Claude sample.
`usage_attributions` holds the tokens of each response of the transcripts, the input records that
the response answers, its tool calls, its subagent and its turn-end line. `usage_cursors` holds how
far YesMerge read each transcript, and the session's title and entry point. `launch_blocks` holds each stretch of time during
which one cause refused launches: the worker cap, memory, the relaunch limit, or a check of the
pacing rule. The prune keeps the current week and the `weeks_kept` minus one weeks before it. The
samples and the failed rows of every vendor and the attributions also keep the 24 hours before
that period. The prune removes each launch block that ended before the period, removes the cursor
of each transcript that no longer exists, and removes nothing while no Claude sample exists.

The table `[usage]` of the machine config holds the settings. A config without the table gives
every default.

| Key | Default | Meaning |
|---|---|---|
| `reserve_share` | 0.20 | the human's share of the remaining week |
| `burst_multiple` | 2 | how many times the even pace of the week the pace check lets the weekly percentage reach |
| `five_hour_ceiling` | 80 | no launch and no Codex reviewer run at or above this five-hour percentage, until the five-hour reset |
| `scoped_ceiling` | 90 | no launch of a Fable model at or above this Fable percentage |
| `stale_sample_minutes` | 60 | the pacing rule limits no launch when the newest sample is older, or when no sample exists |
| `limits_turn_model` | `claude-haiku-5-5` | the model of the one turn of `claude -p` whose `rate_limit_event` line gives the Claude limits |
| `worker_environment_file` | `~/.config/yesmerge/worker.env` | the file of `KEY=value` lines that the runner adds to the environment of every project's workers and headless runs, such as a reviewer run, and of the sampler's turn, and whose `CLAUDE_CODE_OAUTH_TOKEN` signs in the Claude CLI; no process of another vendor's agent CLI, such as a Codex reviewer run or the usage call of `agy`, gets `CLAUDE_CODE_OAUTH_TOKEN`; the variables of the project's `[runner] environment_file` override the variables of this file; its `GH_TOKEN` and `GITHUB_TOKEN` have no effect, because the agents write to GitHub as the App of the section *A GitHub App for the agents*; a missing file refuses each launch |
| `weeks_kept` | 5 | the current week and the previous weeks that the usage tables keep and the week picker offers |

## Notices

A notice is one desktop banner, one Slack line and one ntfy message about one item that waits for
the human. A notice of an item goes once, and no repeat follows. Before it sends, the tool sets the
item's notice clock to the current time in one short write, when the clock is empty. It sends only
when that write changed the clock. When a send failed, the tool sets the clock back, so the next run
sends every channel again. Every failed send goes to the month's `notices-<year>-<month>.jsonl` in
the `logs` folder, and `yesmerge attention notify` then exits 1.

An item that returns gets a new notice, because the end of the item deletes its clock or the return
gets a new key:

| Item | Key | A new notice goes when |
|---|---|---|
| a turn that waits for the human's yes or decision | `pr:<number>:<hash>`, `decision:<branch>:<hash>`, or `session:<id>:<hash>` for a session with no lease | a later stop ends with another last message |
| a launch note | `launch:<branch>` | the note is removed, or a capped note replaces a note of another kind |
| a state of the supervisor step | `supervisor:<state>:<branch>` | the branch leaves the state and returns, as *The supervisor step* says |
| a health source that fails to read | `health:source:<source>` | the source reads again, then fails |
| an urgent log line | `health:urgent:<row>` | the signature's row closes, and the signature returns in a new row |
| a change of the machine config | `machine-config:<time>` | the command changes the file again |
| gh signed out | `runner:gh-signed-out` | a pass logs no failure of GitHub, then a later pass finds gh signed out |

The hash is the first 12 hex characters of the SHA-256 of the turn's last message.

The Slack line goes to the incoming webhook of the Slack channel of the notice's class, as the
column *Slack channel* of the class table below names it. Every project shares the channels,
because each line names its project. The webhook is the first URL that one of these places gives:

1. the environment variable `YESMERGE_SLACK_WEBHOOK_URL`, for every class
2. the variable of the channel in the project's dotenv file `[attention] webhook_env_file`, a path
   relative to the primary checkout
3. the variable of the channel in the machine's notices file, `[notices] environment_file` of the
   machine config, `~/.config/yesmerge/notices.env` by default
4. the first variable of `[attention] webhook_variables` that the project's dotenv file sets

Without any of them, no Slack line goes.

The ntfy message goes to the ntfy topic whose URL, such as `https://ntfy.sh/<the topic>`, the
environment variable `YESMERGE_NTFY_TOPIC_URL` holds. Without the variable, the URL is the first
variable of `[attention] ntfy_variables`, `NTFY_TOPIC_URL` by default, that the project's dotenv
file sets. Without that, the URL is the variable `NTFY_TOPIC_URL` of the machine's notices file.
Without any of them, no ntfy message goes. The topic's name is a secret, because anyone who knows
the name can read the topic.

`yesmerge doctor --project` names the machine's notices file, and says which Slack channels have a
webhook and whether a notice finds a topic. While one of them finds no address, the doctor names
`yesmerge config notices`, which *Set up the notices* below describes. The health step of each runner pass logs at WARNING,
in the health log, each channel and the topic that a project's notices find no URL for.

Each notice has a class, which sets the priority of its ntfy message. The human picks the sound of
each priority in the ntfy app. The message holds the class and the repository as its title, and the
first line of the notice, cut at 200 characters. Slack and the banner get the whole text.

| Class | ntfy priority | Slack channel | The notices of the class |
| --- | --- | --- | --- |
| Urgent | 5 | main channel, `SLACK_YESMERGE_WEBHOOK_URL` | a CRITICAL log line of the health step, the runner's missing heartbeat, a signed-out gh |
| Needs you | 4 | main channel, `SLACK_YESMERGE_WEBHOOK_URL` | a PR that waits for the yes, a decision, a capped branch, and the supervisor states "wedged at a stop for the human", "stuck delivery" and "observation issue closed, delivery open" |
| Good news | 3 | main channel, `SLACK_YESMERGE_WEBHOOK_URL` | none of YesMerge yet |
| Watch | 2 | main channel, `SLACK_YESMERGE_WEBHOOK_URL` | a failed launch, a failed health source, a failing reviewer vendor, a change of the machine config by `yesmerge config set`, and every other supervisor state that sends a notice |
| Report | 3 | reports channel, `SLACK_YESMERGE_REPORTS_WEBHOOK_URL` | each `yesmerge attention notify` with a key and without `--class`, such as the notice of the weekly vendor check |

The human picks the channel of each variable when the human creates its webhook, such as
`#yesmerge` for the main channel and `#yesmerge-reports` for the reports channel. Every class but
Report goes to the main channel, so that a failure and its recovery stand together with their times.

ntfy plays no sound at priorities 1 and 2, so only Watch is silent. A report plays a sound, because
the Slack channels stay muted and ntfy is the one alert of an event.

A notice can link a page, such as a PR on GitHub. The Slack line then gets a button that opens the
page, and a tap on the ntfy message opens the page.

The Stop hook sends the notice of a turn that waits for the human's yes or decision. The notice
names the repository, what the turn waits on and the session, such as
`acme/widget: PR #5 waits for your yes, in the session "backlog/12"`. The session's name is its
title in the Claude app, which the newest `custom-title` record of its transcript holds, cut at 80
characters. A session without a title goes by its id. A turn at `GATE: approval #<pr>` links the
PR. A decision names and links the PR of the work item of the session's newest lease, else the
backlog issue of the item's branch `backlog/<n>`. A decision of another branch without a PR names
the branch and links nothing, and the decision of a session with no lease names neither.

The notice of a session that Remote Control reaches, such as a session of the Claude app, also
links the session, at `https://claude.ai/code/<the Remote Control id>`. The Slack line then gets a
second button, "Open the session", and a tap on the ntfy message opens the session in place of the
PR or the issue. The hook reads the Remote Control id from the field `bridgeSessionId` of the
session's file under `~/.claude/sessions/`, which Claude Code does not document. A worker has no
such id, so its notice links no session. A failed read goes to the hook log, and the notice goes out
without the session.

At its end, each runner pass that is not a dry run sends the notice of each launch note of each
project whose runner switch is on, under the item `launch:<branch>`. The notice starts with the
project's repository, such as `acme/widget: backlog/12 did not launch`. The pass skips a note
when the branch has no open work item and the branch's newest work item closed after the note was
written. It also skips
every throttled note, because a throttle ends without the human. The runner throttles a launch at
the worker cap, short of memory, by the usage pacing, at the relaunch cap and at the daily cap of
backlog and tier-auto starts.
The relaunch cap refuses the fourth relaunch of a branch in one local day. The first such refusal of
a day also appends one ERROR line to the runner's error log, so that the health step files an issue
for the branch. The day's count leaves out a launch that failed before its worker started, such as at
a step of `[setup]`.
A skipped note stays until a `settle` or a `clear`, or until the next launch settles it.
A pass settles the throttled note of a backlog issue that no pass tries. Examples are a held issue,
whose only launch is Start now, and an issue whose PR closed, which no launch starts.
A pass also settles the failed note of a branch that has no open work item and that the pass did not
try.

### Set up the notices

Create the address of each channel that you want first. At the prompt of a channel that you do not
want, press Enter.

- **An ntfy topic**: Install the ntfy app on the phone, and subscribe to a topic with a long random
  name, such as `yesmerge-` and 20 random letters. The address is `https://ntfy.sh/<the topic>`.
- **A Slack webhook**: At https://api.slack.com/apps, create an app from scratch in your
  workspace. Turn on *Incoming Webhooks*, then add a webhook for the channel, such as `#yesmerge`.
  Slack shows an address that starts with `https://hooks.slack.com/services/`. Add a second webhook
  for the reports channel, such as `#yesmerge-reports`.

Then run `yesmerge config notices` in a terminal of your own, outside Claude Code. The command asks
for the ntfy topic and for the webhook of each Slack channel in a hidden prompt, so no address
passes through a chat. At each prompt, paste the address, press Enter to keep the address that the
file holds, or type `-` to remove it.

The command then sends a test notice to each address that the file will hold. It writes the file
only when every test notice went out. The command keeps every other line of the file, and gives the
file the mode 600 on macOS, Linux and WSL2. It refuses to run inside a Claude session, such as a
command with the prefix `!`, and in a shell without a terminal. The lookup orders above decide
whether a notice takes an address of the file or another one.

## Attention

An attention item is one thing that waits for the human. Each `yesmerge attention` command acts on
the project whose repository holds the current folder. Each notice of the command starts with that
repository, such as `acme/widget: <line>`.

- `yesmerge attention notify <key> --text <line>` sends the item's notice by the rule of
  *Notices*. The command keys the item by `<key>` as given, such as `vendor-check:<day>`.
- `--class <class>` gives the notice the class `urgent`, `needs-you`, `good-news`, `watch` or
  `report`, in place of the default class of the item. The human tests the sound of a class with a
  test key, such as
  `yesmerge attention notify test:urgent --class urgent --text "a test of the Urgent sound"`. A
  key sends its notice once, so a second test of the class needs a new key, such as `test:urgent-2`.
- `--link <url>` gives the notice of a key the Slack button "Open the report", and a tap on the ntfy
  message opens the address. An address of `127.0.0.1`, such as a page of the dashboard, opens only
  on the Mac that runs the dashboard. The command
  refuses `--link` beside `--session`.

In place of a key, `--session <id>` names one decision that the session waits at. The decision key
is `decision:<branch>` of the session's newest lease on the project, open or ended. A session with
no lease at all uses `session:<id>`. The item's key is the decision key, a colon and the hash of
`--text`, so only a new text sends a new notice. The notice of a decision ends with the decision
key in parentheses, without the hash.

## The supervisor

The supervisor finds work that stopped moving and that no other part of the runner picks up. The
supervisor has three parts. The supervisor step closes or restarts such work in every runner pass,
and sends a notice about the work that the step cannot move. The health monitor files an issue for
each new error in the logs. The runner watchdog restarts the runner job when its passes stop.

### The supervisor step

The runner pass runs the supervisor step for each project whose runner switch is on, after
the launches and before the notices of the launch notes. A subject is a branch of the project that
has an open work item, an open PR, a launch note or an open delivery.

The step reads the facts of each subject from what the pass already read: the board, the database,
the session list, the process table and the transcripts. The step reads three more facts from
GitHub: the PR of a subject with no open PR, the items that an After line names and how each item
closed, and the state of the issue of a `backlog/<n>` branch whose issue is not among the open
issues that the pass read. An issue or a PR is gone when GitHub shows nothing under its number, such
as a deleted issue. GitHub can hide an item for some hours and show the item again. The step then
gives each subject the state of the first row of the table below whose condition holds, and runs
that state's action. The rows apply in the order of the table, and the last row holds for every
subject. A holder is the session of the branch's open lease, and the holder idles when it is at
rest.

| State | Condition | Action or notice |
|---|---|---|
| wedged at a stop for the human | a runner worker is wedged, as `src/yesmerge/domain/wedge.py` reads it, and its last turn-end line is `GATE: decision` or `GATE: hold` | a notice at once |
| tried by the pass | the branch is a launch candidate of this pass | none |
| stuck delivery | the delivery is stuck, as *Deliveries* defines it | a notice at once |
| delivery in progress | the delivery is open or owes a production check | none |
| merged, item open | the PR merged with no delivery, and the work item is open | file each command of the section "After the merge" as a `human-action` sub-issue of the backlog issue, as *The issue of the PR* says. Without a command, close the issue. In both cases, close the work item as completed last. |
| issue dropped, item open | the backlog issue closed, the work item is open, and no PR is open or merged | close the work item as resolved, and settle its note |
| PR closed, item open | the PR closed, the work item is open, and no session holds it | close the work item as abandoned |
| waits for the human | the last turn-end line is `GATE: decision`, `GATE: hold`, or `GATE: approval #<n>` while PR n wants a yes | none |
| capped, work finished | a capped note, and the branch's work finished after the note | clear the note |
| capped | a capped note | none |
| blocked issue | the backlog issue is open and its After line names an item that is open or that closed without being done, the work item is open, and no PR and no session exist | close the work item as dropped, so the issue waits in the backlog line |
| no worker started | the backlog issue is open, the work item is open, no PR and no session exist, and each lease of the work item ended at a launch that failed before its worker started, such as a failed stage A | close the work item as dropped and keep its note, so the issue rejoins the backlog line and the next pass tries it again |
| ended without a PR | the backlog issue is open, the work item is open, and no PR and no session exist | close the work item as dropped and settle its note, so the issue rejoins the backlog line, and at the second such ending write a capped note instead and send its notice. A work item of the row "no worker started" counts as no ending |
| issue gone, item open | the backlog issue is gone, the work item is open, and no PR and no session exist | close the work item as dropped and settle its note, so the issue rejoins the backlog line when GitHub shows the issue again |
| idle interactive holder | an interactive session idles for 60 minutes or more on an open tier-auto PR | end the lease of the session |
| long wait | a live session holds the branch, and its last turn ended at `GATE: waiting` 90 minutes or more ago, with no model response since | a notice at once that names the session and the waited job |
| PR gone, item open | the PR is gone, the work item is open, and no session or an idle one holds it | a notice that names the command that closes the work item, at the time that the row "idle work" gives |
| idle work | the work item is open, no PR is open or merged, and no session or an idle one holds it | a notice 24 hours after the rest began, else after the newest lease ended, or began while the lease is open, or after the work item started when the item has no lease |
| throttled | a throttled note | a notice once the note is 24 hours old |
| failed note, work ended | a failed note, and no open work item | settle the note |
| stalled PR | the PR is open and did not move in the last 3 hours | a notice at once |
| moving | a session holds the branch in a turn or idles for under 60 minutes, or the PR moved within 3 hours | none |
| unrecognised | every subject | a notice at once |

The step ends the lease of an idle interactive holder and leaves the session running. A launch then
passes over a session at rest whose newest lease of the branch ended that way, so the next pass
resumes the PR. When the human writes in the worktree again, the lease rule of *The guard* decides
whether the lease moves back to the session.

Each notice of the step names the project, the branch, the state and one command that shows more.
The notice of a long wait names the session, the waited job and the minutes of the wait in place of
the command.
The step sends a notice once per branch and state, under the attention item
`supervisor:<state>:<branch>`. At the end of the step, the step deletes the item of each state that
its branch left, so a later return of the branch to that state sends a new notice.

Each action and each notice of the step adds one line to `supervisor-<year>-<month>.jsonl` in the
`logs` folder. The line names the project, the branch, the state, the action and the result. The
result is `done`, `notice sent`, `a send of the notice failed, as the notices log says`, or the
error of the action. An action that fails is printed and logged, and the step goes on with the next
subject. A real run prints one line per action and per notice. A dry run of the pass prints one line
per subject, `<time> supervisor: <subject> is "<state>": would <action>` or `: nothing to do`, and
writes nothing. The subject is `#<n>` for a branch with the open PR n, and the branch otherwise. A
subject whose facts the step cannot read prints
`<time> supervisor: <branch>: could not read its facts: <error>`, and the step keeps that branch's
notices.

### The health monitor

The runner pass runs the health step for each project. For every project, the step logs each Slack
channel and the ntfy topic that the project's notices find no URL for, as *Notices* says. The rest
of the step runs for each project whose `yesmerge.toml` holds a `[health]` section. The section names the project's log sources, and `yesmerge init` writes a commented
example of it. Each pass, the step reads every source since the source's cursor, and keeps each
line at a level of `error_levels` or `warning_levels`. The first read of a new source reads the
lines after the newest pass after which every source held a cursor. So a source that one release
adds and writes counts the lines before its first read. A `text` source, whose lines carry no time, reads from the end of its file. The levels are those of the section *Log
levels* of the coding standard. A line of a `jsonl` source that is not blank and is not a JSON object
is a line at level ERROR, with the message `a line of <source> is not a JSON object`.

- The step groups the lines by signature. A signature is the line's service and message, with each
  URL replaced by `<url>`, each path by `<path>`, each id by `<id>`, each other run of digits by `<n>`, and each run of
  whitespace by one space. An id is a run of 7 or more hexadecimal characters that holds at least
  one digit and one letter from a to f.
- The new signatures of a pass at an error level get one backlog issue at once, with the label
  `log-error`. The title is `Health review: ` and the signature, or the count of the signatures
  and the first one. For each signature, the issue gives the count, the first and the last time,
  and the time and the log file of the three newest lines. The issue leaves out the raw lines,
  which can name the machine's folders and projects, so the worker reads each line in its log file.
  The issue's worker fixes the shared cause and files a backlog issue for each signature of another
  cause. A line at a level of `urgent_levels` posts a notice at once, and its
  issue carries the label `urgent`, which the runner starts before every other backlog issue.
- While an error repeats, the open issue gets one comment a day. An issue closed as completed ends
  the rows of its signatures, and the next line of a signature files a new issue that names the
  earlier one. An issue closed as not planned keeps its signature counting, and files nothing. A
  line at a level of `urgent_levels` ends that state when it comes more than 14 days after the
  close, because the signature can return with another cause. The line then posts a new notice and
  files a new issue that names the earlier one.
- A line at a level of `warning_levels` is only counted.
- From Sunday 06:00 local time, the step measures the signal `repeated-problems` once for the week
  before, on each file of the category code or instruction document. The signal fires on a file with
  `[direction] repeated_problems` or more problems in that week, and files the direction issue of
  the file. A problem is an escape repair whose merge changed the file, or an escalated defect on
  the file. The escalated findings of one defect, such as two reviewers' findings under one dedup key,
  count as one problem. The counts of a file start at the close of its newest closed direction issue when that
  came in the week. A failed measure leaves the week, so the next pass measures again.

The table `[health] issue_repos` of the machine config maps a project's repository to its issue
repository, each as `<owner>/<name>`, such as `"yesmerge/yesmerge" = "acme/private-reports"`. The
health step, the vendor step and the weekly-report step of a project file their issues in its issue
repository. A project that the table leaves out files in its own repository. Before each filing in a
repository other than the project's own, the step reads whether that repository is private. On a
public repository, or on a failed read, the step files nothing, prints why, and tries again at the
next pass. Each signature row keeps the repository of its issue, so the step reads, labels and
comments on that issue there, also after the table changes.

The vendor step files the week's vendor-check issue, from Sunday 06:00, for each project whose
`yesmerge.toml` holds a `[vendors]` section. The issue's worker reads the news and the guides of the AI
vendors that the project uses, and files one backlog issue for the work that each change asks for. A
place where the project differs from what a page or a guide says today, such as a wrong price, counts as
a change. A new feature, a recommendation or a best practice gets an issue only when the worker can name
the place in the project to change. A change that an earlier report or an issue names gets no second
issue. The worker writes the week's report every week, to
`~/.local/share/yesmerge/vendor-reports/<owner>/<repo>/<report Sunday>.md`. The report Sunday is the
Sunday from whose 06:00 the step files the issue. The report holds the line
`**Needs you:** yes, <short reason>` or `**Needs you:** no`. The worker also sends a notice every week,
which links the vendor-check issue, so a week without the notice means that the check failed.

A moved issue is an issue that a project's issue repository holds, apart from the project's own
repository. The text of a moved health review and of a moved vendor check names the project's
repository and its primary checkout. Their worker runs in the checkout of the issue repository,
reads the code in the project's checkout, and files each task from there, with
`cd <the primary checkout> && yesmerge backlog file`. The worker of a moved vendor check also sends
its notice from there, so that the notice names the project. The worker of a moved health review opens no
PR. It files each fix as a task with the label `escape`, and names each task on the review in a line
`Public task: <owner>/<name>#<m>`. It then removes the label `backlog` from the review and leaves the
review open. The health step closes the review and its rows once every named task has closed. The
review closes as completed when every task closed as completed, and its rows take the newest close
time of the tasks. Otherwise the review closes as not planned, and its rows only count.

YesMerge writes the field `level` on each line of its own logs, and `~` in place of the home folder
in each text of the line. YesMerge's own `yesmerge.toml` declares its `[health]` section over the
logs, so the issues land in YesMerge's repository. Each of
these JSON logs of the `logs` folder is one source: `runner-errors`, `hooks`, `notices`,
`supervisor` and `guard`. The step's own log, `health`, is no source, because the step writes the
log only at INFO and WARNING. The source `runner-stderr` reads each traceback of `runner.err.log`, the raw standard
error of the runner job, and each line that says the runner's error log could not be written. The
pass writes each other failure to `runner-errors`. The source
`dashboard-stderr` reads each traceback of `dashboard.err.log`, the raw standard error of the
dashboard job.

The command source `contract-tests` runs `yesmerge health contract-tests --since <time>`, which
runs the contract tests, `uv run --frozen pytest -m contract`, in the primary checkout once a day.
The contract tests check the interfaces of Claude Code, Codex, GitHub and launchd that YesMerge
reads. The command prints an ERROR line for each test that failed, or for a run that pytest could
not finish within 45 seconds, and one INFO line for the run.

### The runner watchdog

A pass of the launchd job `com.yesmerge.runner` writes its end time to the heartbeat,
`runner-pass.stamp` beside the database, after its last step. A pass that crashes writes no
heartbeat. The pass knows the job by the variable
`XPC_SERVICE_NAME=com.yesmerge.runner` that launchd sets. A pass run by hand, and the pass of
`yesmerge complete`, leave the heartbeat alone.

`yesmerge dashboard serve` runs the watchdog in a thread of its own. The watchdog reads the
heartbeat at its start and every 5 minutes. The heartbeat is stale when it is 20 minutes old or
older, the 5 minutes that the job may wait before the next pass plus 15 minutes that the pass may
run. A missing heartbeat is stale once the dashboard has run 20 minutes.

For each stale heartbeat time, the watchdog runs `launchctl kickstart -k` on the runner job once,
which ends a pass that hangs and starts a new one. The watchdog then sends one notice through the
project of the repository that `[supervisor] home_repository` names. On a machine that never
registered that repository, the notice goes through the project registered first. `watchdog.json`
beside the database holds the stale time, whether the restart succeeded and whether the notice went
out, so a restarted dashboard acts on that time no second time. A notice that failed goes again at
the next check. When the heartbeat time moves, the watchdog removes `watchdog.json`.

## Complexity

The `[complexity]` section of `yesmerge.toml` names the commands that start ruff and complexipy.
Each command measures the worktree of the current folder, or reads the work item of a PR.

`[project] test_paths` of `yesmerge.toml` holds the glob patterns of the test files, such as
`**/tests/**`. The default matches the test files of Python, Go, JavaScript, TypeScript, Ruby, Rust,
Java and Kotlin, such as `store_test.go`, `cart.test.ts` and `src/test/java/CartTest.java`. The
default leaves out the Python name `*_test.py`, because a source file can have that name too. The
complexity commands leave a file that one pattern matches out of the source delta.
`yesmerge review launch` counts such a file as test code when it picks the vendors of round 1 by
`[review.round1]`. The key stands outside `[complexity]`, so a project without ruff and complexipy
sets its test patterns too. A file that still sets the old key `[complexity] test_paths`
keeps its patterns, and `yesmerge doctor --project .` warns until the key moves.

```bash
yesmerge complexity checkpoint --kind feature --pr <n>             # at a commit
yesmerge complexity checkpoint --kind review_round --label round1  # at a commit
yesmerge complexity fix --comment <review comment URL>             # before the fix is committed
yesmerge complexity delta --pr <n> --json
yesmerge complexity report --pr <n>
yesmerge complexity summary --pr <n>
```

ruff and complexipy measure only Python files. A PR that changes no Python file passes the gate's
check `checkpoint` without a measure, so the tier-auto budget, the size smell and the high-risk
rule do not measure it. `yesmerge doctor --project .` prints a warning while the checkout holds no
Python file, because then no PR of the project gets a measure.

A project whose `yesmerge.toml` has no `[complexity]` table measures no PR either. Its PRs pass the
check `checkpoint` without a checkpoint, and `yesmerge evidence run` records none.

Every delta is taken from the merge base of the branch with the default branch of `origin`, which
the command fetches first. A checkpoint measures each changed Python file at that merge base and at
the head, so a merge of the default branch moves the base of the next checkpoint. A feature or
review_round checkpoint needs a clean worktree, and a rerun at the same head measures nothing again.
The kind `baseline` records nothing and only prints a notice, for a `[setup]` step that still passes
it. A checkpoint prints
the head's delta, the forecast note when the issue of a `backlog/<n>` branch holds a Forecast line,
and the alarms, which never block anything. The forecast note compares the forecast with the net
code lines of the head: the lines that hold code, outside a comment and a docstring. When the newest feature row raised the source cognitive
complexity by 10 or more, the checkpoint prints `high-risk PR`, and `yesmerge review launch` then
lets round 2 run on an accepted finding of round 1 of any score. Each row keeps the totals of each changed Python file
at the merge base and at the head, and the net lines that the files other than Python gained since
the merge base. `yesmerge complexity fix` prints what one fix moved against the row before it,
such as `+2 lines in files other than Python` for a fix of a document. It compares the changed
files of the two rows, each against the merge base, so a new YesMerge that measures other files
between the two rows moves no number.

A feature or review_round checkpoint of a work item with a PR brings the PR's complexity summary
comment up to date. With `--pr <n>`, the checkpoint first writes the PR number onto the work item. The
first checkpoint after you open the PR needs the flag, because the work item may hold no number yet.
`yesmerge complexity summary --pr <n>` brings the comment up to date too, and prints the summary.
The summary comment in the PR's conversation holds the tier, the number the gate reads, a table of
the files whose numbers moved, and the warnings, and the tool edits it in place. A GitHub failure
makes the command exit 1.

## Model roles

`yesmerge model <role>` prints the model id of a role of the development cycle: `claude-strong`,
`claude-strongest`, `codex-fast` or `codex-strong`. `src/yesmerge/domain/model_roles.py` is the one place these ids
live, so a model upgrade changes one line there. A review skill reads a reviewer's model with this
command. A runner's worker starts on the `claude-strong` model unless `[runner] worker_model`
names a command that prints another id.

## Reviews

A review run is one review of a PR by one reviewer at one head, with the findings the reviewer
filed. Each `yesmerge review` command acts on the project whose repository holds the current
folder. A command that names a PR takes the work item that carries the PR's number. Without one,
it takes the open work item of the PR's head branch and writes the PR's number onto it.

Each `yesmerge review` command acts on the runs of stage E, the independent review. The stored
runs of the removed page review carry the column `page`. No `yesmerge review` command, no dashboard
tab, no signal of the direction check and no check of the merge gate reads them. The close of a work
item still counts the tokens of every reviewer session, those of the stored page-review runs too.

- `yesmerge review launch --pr <n> --review-number <k> [--vendor <vendor>] [--files <text>]
  [--prompt <file>] [--spec-pr]` starts every reviewer
  run of the round at the head of the current folder, waits for all of them, and prints the output
  and the exit status of each. With `--vendor` or `--reuse`, the command starts that one reviewer run in the same way, also at a head where a launch of the run ended.
  The round and the vendor give the
  model and the effort, and `--spec-pr` gives round 1's Codex reviewer run the strong model. Round 1
  runs the vendors of `[review.round1] code`, Codex, Claude and Gemini by default, on a PR that changes code or test code, and of
  `[review.round1] all`, Claude and Codex by default, on every other PR, and with `--spec-pr` the reuse
  reviewer too. Round 1 skips the run of Codex or Gemini when the PATH of the reviewer run does not
  find its agent CLI, `codex` or `agy`, and writes the run's launch file with the reason. The reuse reviewer of a round's
  launch gets no `--prompt`. Round 2 runs the
  vendor that `yesmerge review later-reviewer`
  prints, and a later round runs the vendor of the round before it again. The command starts each
  reviewer run in a launch of its own with `--vendor` or `--reuse`, outside the command's process
  tree, and the launch writes its output to `<vendor>_launch.out` beside its other files. A kill of
  the command ends no reviewer run. The same command run again at the same head waits for each launch
  that still runs, and starts no reviewer run whose launch at that head ended. A later round run again
  keeps the vendor whose launch at that head started. The command refuses to start round 1 before
  the gate's check `evidence` passes at the head. It refuses a later round only at a head with a failed
  check, because the whole suite runs again only after the last round. The check `evidence` needs a
  passed `yesmerge evidence run` and a passed stage-D record, except on a documentation-only PR. The
  command skips the check in a project without `[checks]`, where `yesmerge evidence run` cannot run. The
  same command run again skips the check when it starts no reviewer run. When files of the checkout
  changed during a reviewer run, the command names them. It then drops the findings of a Gemini run, which has no sandbox, and keeps the findings
  of every other run with a warning. After round 1, the command
  writes the findings history of the vendor's newest finished run of the round before, as
  `yesmerge review transcript` writes it, beside the findings file, and passes that run's head as the
  prior head. A vendor without findings in the round before gets the round-1 request. The command
  builds the prompt from the files of `src/yesmerge/prompts/reviewer/` and fills their slots from
  its options. `--prompt`
  replaces the round's review request with the file's text, and the command fills the same slots
  in it. The reviewer run starts with the variables
  of `[usage] worker_environment_file` of the machine config, the variables of `[runner] environment_file`
  over them, and with the Stop hook off. A Claude reviewer run starts with the reviewer
  settings file and denies every call that the file does not allow. The command writes the reviewer run's
  output to `<vendor>.log`, and the run's model, head, start, end, exit status, session id,
  and comment URLs to `<vendor>_launch.json`. Both files sit in `review-launches/pr-<n>-review-<k>/`,
  in the worktree's git folder, which `git status` does not list and `git worktree remove` removes.
  The command prints both paths. A
  Claude reviewer run writes its findings to a JSON file under `/tmp`, and the command posts each finding
  on its diff line. A finding whose line GitHub refuses goes to the PR's conversation. The command
  exits 1 when a reviewer run exited non-zero, or when a launch of the round ended without its exit status.
- `yesmerge review record --json <file>` writes one run and its findings in one transaction. The
  file holds `run` and `findings`. The run names `pr`, a 40-character `head_sha`,
  `review_started_at` with a UTC offset, and `reviewer_session_id`, which may be `null`. The
  optional key `page` takes only `false`. A run that failed carries no findings. Each finding
  carries its `comment_url`, and a `fix_disposition` other than `none` exactly when it failed no
  gate. The command refuses a
  second record of one run and names the stored run. It warns when no Claude transcript and no
  Codex rollout carries the session id, because the close then counts none of the run's tokens.
  For a Codex or Gemini run, it stores the tokens of the run's rollout or kept answer in the column
  `usage` of `review_runs`, and warns when it cannot read them. A Claude run stores no tokens there,
  because the usage records hold its session. A second record keeps the stored tokens.
  Then it resolves each open review thread that a finding of the run starts and that holds a reply.
  When that resolution fails, the command warns, keeps the record and exits 0, and a second record
  of the run resolves the threads.
- `yesmerge review status --pr <n> --head <sha> --json` prints whether a run that
  finished and was not contaminated reviewed the head, and the head of each vendor's newest run
  that finished.
- `yesmerge review transcript --pr <n> --vendor <vendor> --review-number <k> [--role substitute]
  --implementer-model <model> --out <file>` writes the file of prior findings that a later
  round's reviewer reads: the vendor's findings of round `k`, and the replies under them without
  the other vendor's name. It exits 1 with "no recorded findings" when round `k` holds none for
  the vendor, and refuses while the PR holds no run of round `k` at all.
- `yesmerge review fill-places` fills the path and the line of each recorded finding of every
  project that holds a comment URL and no path, such as a finding recorded before migration 0025.
  It reads the comments of each PR once. A comment on the diff gives its file and the line at the
  commit it was posted on. A comment of the conversation gives a place only when it starts with the
  tag and `` `<path>:<line>` ``, as the launch posts a finding whose line GitHub refuses. The command
  writes each PR's places in one transaction, prints one line per PR, and ends with the count of each
  outcome. A second run reads only the findings that still hold no path.

`yesmerge work close` and the supervisor step of the runner pass add the tokens of each reviewer session to the tokens of the
item's lease windows: a Claude reviewer's from the start of its first run to the close, and a Codex
reviewer's whole rollout.

## The direction check

The direction check asks a fresh headless session, the challenger, whether a PR or a file goes in
a wrong direction. The challenger reads a material folder under `/tmp`, edits nothing, and ends
its report with answer lines that the command reads. Each `yesmerge challenge` command acts on the
project whose repository holds the current folder. The table `challenges` holds one row for each
run that answered.

A signal is a measured event that can show that something is wrong in a pull request or in a file,
such as three failed fixes of one failure. The `direction-check` skill owns the signals. Eight
signals fire on one PR: `escalation`, `forecast`, `failed-fixes`, `second-review`, `complexity`,
`review-fixes`, `protected-change` and `contradiction`. Three signals fire on one file: `sequence`, `same-cause` and `repeated-problems`.
The `direction-check` skill says when each signal fires: *The signals* for a signal on a PR, and
*The direction check of a file* for a signal on a file. `PullRequestSignal` and `FileSignal` of `src/yesmerge/models/challenges.py` list the signals.

`yesmerge review record` and `yesmerge complexity checkpoint` run the challenger, as
`yesmerge challenge pr` does, on each event of a signal on a PR that holds no answer, and print each
answer. The run takes 1 to 5 minutes, and the command waits for it. The gate prints the command that
answers the first such event. A signal on a file files a direction issue,
a backlog issue with the labels `direction` and `backlog` that names one file. While the direction
issue is open, the runner starts no other backlog issue whose Where line names the file, and writes
a `throttled` launch note on each such issue.

- `yesmerge challenge pr <n> --signal <name> [--finding <id>] [--reason <line>] [--other <pr>]` starts
  the challenger of one PR, posts its report as one comment on the PR, stores the answer and prints
  it. At the signal `escalation`, the option `--finding` names the escalated finding. At the signal
  `failed-fixes`, the option `--reason` names the failure and its failing boundary, as *The third
  failed fix* of the cycle standard says. At the signal `contradiction`, the option `--other` names
  the PR of another session in the same repository, open or merged, that makes the opposite choice
  on a decision of the PR, and the option `--reason` names the decision and the two choices. The
  command refuses `--reason` at every other signal, and `--other` at every signal but
  `contradiction`.
  At every other signal, the prompt of the challenger holds the line of the event. The answers that the PR already
  holds stop no run. After two failed runs it moves the PR to the human, posts the logs and exits 1. When both runs exited with an error, such as a refused connection, the command starts two more runs. A Cloudflare block and an expired login start no more runs, because a further run repeats them. When every run exited with an error, the command prints the cause. The PR then keeps its tier. The gate prints the command again for an event without an answer, and a later call can run the challenger again. The stored answer `keep`,
  `keep, apply the fix`, `keep, leave the fix out` or `change, rewrite` keeps the tier. When the
  command stores `keep, leave the fix out`, it tells the worker to file the fix as a backlog issue.
  The answer `change` moves a tier-auto PR to tier human. At the signal `failed-fixes` the command
  stores `change` whatever the report advises. At the signal `escalation` the command stores `change`
  for the answer `keep, leave the fix out` on a finding that scores 9 or 10, so that only the human
  lets the PR merge without that fix.
  At the signal `protected-change`, the run is the small-change check, which answers `small` or
  `not small`. The table `challenges` stores them as `keep` and `change`. A `not small` demotes a
  tier-auto PR with the trigger `list-item` on item 8 of the tier-human list, so that a yes on an
  issue that covers item 8 covers the PR.
  At the signal `contradiction`, the command reads the other PR before any run. It refuses the PR
  itself, a number under which the repository holds no PR, and a PR that closed without a merge. The material of the run adds
  `pull_request.md`, the title and the body of the PR, and `other.md` and `other.patch`, the text, the
  state and the diff of the other PR. The challenger answers `keep this choice`, `take the other
  choice` or `ask the human`, and the table `challenges` stores them as `keep`, `change-rewrite` and
  `change`. `ask the human` demotes a tier-auto PR with the trigger `list-item` on item 9 of the
  tier-human list. Each other answer moves a tier-auto PR with the trigger `contradiction`, which
  keeps the tier while `[tiers.human] contradictions` is at `auto`. A tier-human PR keeps its tier at
  every answer.
- `yesmerge challenge file <issue>` starts the challenger of the file of a direction issue, posts
  its report on the issue, stores the answer, and prints the answer, the cause and the fate of each
  waiting issue.
- `yesmerge challenge close <issue> --note <line> [--entry <rank>|none]` posts the note, closes the
  direction issue as completed and closes its worker's work item. A close by any route ends the
  pause of the file. When a judge stored its ranked list on the issue, `--entry` records the rank of
  the entry that the human chose, or `none` for no entry. The command refuses to close such an
  issue before the choice is recorded.
- `yesmerge challenge choice <answer id> --entry <rank>|none` records the human's choice of the
  ranked list of a judge's answer, such as a judge of a run with `--path`, which has no direction
  issue.
- `yesmerge challenge designs --challenge <id>` or `--path <path>` starts one inventor per seat of
  `[direction] inventors` at the same time, then a judge that ranks every option and
  design in one list. `--challenge` takes the answer of a challenger of a file, and the command
  posts the judge's report on that answer's direction issue. After the judge's report, it posts
  each inventor's report as a comment of its own, under a header that names the model and the
  report's letter. With `--path` it prints the judge's report, and writes each inventor's report
  into a folder of the run's logs that it prints. The command leaves out the inventor of each seat
  whose agent CLI the PATH of the run does not find, such as `codex`. It also leaves out the Codex
  inventor when Codex is out. With `--challenge`, until the table `shadow_rankings` of the machine
  holds six rows, the command starts a shadow run beside the inventors. The shadow run reads the
  challenger's report and the material, and gives a ranked list of its own designs and of the
  challenger's options. The command stores the list beside the judge's in the table
  `shadow_rankings`, and prints and posts none of it. A failed shadow run changes no exit status.
- `yesmerge challenge list` prints the list of keeps, newest first: each "keep" answer, and each
  "change" of a file whose cause is the code.

At tier auto the gate's check `escalations_answered` fails while an escalated finding holds neither
the answer `keep, apply the fix` nor the answer `keep, leave the fix out`. One answer holds for each
escalated finding of one defect: the findings that share one `dedup_key`, and each finding that names
the first finding of the defect in `same_defect_as`. The gate's check
`direction` fails while an event of the signal `forecast`, `second-review`, `complexity` or
`review-fixes` holds no `keep` answer. At the signal `second-review` the answer `change, rewrite`
passes too. The gate's check `protected_paths` reads the signal `protected-change`, as the section
*Tiers* says. At tier human the checks `escalations_answered` and `direction` pass, because the
human's yes answers every event.

The table `[direction]` of `yesmerge.toml` holds the numbers of the signals on a file, the files
that the signals `sequence` and `repeated-problems` ignore, and `evidence`, the files that a run may read as evidence from
real use. Its list `inventors` holds the inventor seats, the vendors whose inventor
`yesmerge challenge designs` starts. The default is `claude` alone. A project can add `codex`, or
`gemini` for an `agy` inventor. The template that `yesmerge init` writes lists the defaults.

## Evidence

An evidence row is the result of one check at one head of a PR: `precommit`, `tests` or `stage_d`.
Each `yesmerge evidence` command acts on the project whose repository holds the current folder, and
finds the work item of the PR as `yesmerge review` does.

- `yesmerge evidence record <pr> precommit|tests|stage_d --passed|--failed --detail <text>` stores
  the result at the head of the current checkout, in place of the result of the same check at that
  head. A passed check after a failed one therefore counts. The command refuses a checkout whose
  head differs from the PR's head, read live from GitHub, and names both commits. `tests` requires
  `--test-command <command>` and `--changed-line-coverage <n>`, from 0 to 100. `stage_d` requires
  `--exercised <text>`, the neighboring case that the check exercised, and the failure path when the
  check ran one. After it
  stores a `stage_d` result, the command posts the result on the PR from `--exercised` and
  `--detail`, in a comment that starts with `[Claude]` under Claude Code and with no prefix
  otherwise. The command refuses a PR that is not open.
- `yesmerge evidence record <pr> stage_d --carry-over` stores at the head of the current checkout
  a passed `stage_d` result with the `--exercised` text of the PR's newest `stage_d` result, and
  names that result's head in the detail. It posts the result on the PR like any `stage_d` result.
  The command refuses a PR whose newest `stage_d` result is missing, failed, or already at the
  current head.
- `yesmerge evidence run <pr>` runs the `[checks] precommit`, `tests` and `coverage` commands of
  `yesmerge.toml` in the current checkout, and stores `precommit` and `tests` at its head as
  `record` does. The command writes the whole output of each command to a log file under the
  checkout's git folder, and prints each log file's path. `tests` holds the last line the tests
  command printed, and the changed-line coverage that the coverage command printed. The tests
  pass only when the coverage command passes too, and the coverage is at or above
  `[checks] min_changed_line_coverage`. A `precommit` or a `coverage` of `"none"` runs nothing:
  the command stores `precommit` as passed, or `tests` without a coverage. A failed pre-commit
  stops the run before the tests. On a documentation-only PR, whose every changed file is an added, modified or removed
  `.md` under `docs/` outside the paths of `[checks] tested_documents`, the command runs neither
  the tests command nor the coverage command. The
  command then stores `tests` as passed, with a detail that says why, and with no test command and
  no coverage, so the verdict of `yesmerge evidence show` fails. The gate's `evidence` check passes
  such a PR without any result, because the check reads the PR's files at the gate's head. The
  command refuses a checkout that holds changed or untracked files that git does not ignore, and
  names those files. The command also refuses a checkout whose head lacks
  `origin/<the default branch>`, and prints the merge command. The command exits 1 when a
  check failed.
- `yesmerge evidence show <pr> --head <sha> --json` prints the results at that head and their
  verdict. The verdict passes when all three checks exist and passed, `tests` ran the
  `[checks] tests` command of `yesmerge.toml`, and `tests` recorded its changed-line coverage at or above
  `[checks] min_changed_line_coverage`, a percentage. A project that leaves the setting out gets 80%,
  and a project that sets 0 accepts any coverage. A project whose `[checks] coverage` is `"none"`
  needs no coverage. The verdict of a project without `[checks]` fails.

## Tiers

The database owns the tier of a PR's work item, and the PR's tier label shows it. The first row of
a work item is its intake, and the newest row is its tier. Each `yesmerge tier` command acts on the
project whose repository holds the current folder, and finds the work item of the PR as
`yesmerge review` does.

- `yesmerge tier show [<pr>] --json` prints the intake, the tier, the path of every tier the work
  item held, and the newest cause and reason. Without a PR it prints the same for every open work
  item.
- `yesmerge tier demote <pr> --trigger list-item --reason <text>` moves the tier from auto to
  human. The trigger `contradiction` refuses, and prints the
  `yesmerge challenge pr --signal contradiction` command that settles the contradiction. `yesmerge challenge pr` moves the tier
  itself, with the triggers `escalation`, `failed-fixes`, `forecast-overrun`, `challenge`,
  `contradiction` and `list-item`.
- `yesmerge tier promote <pr> --ground <ground> --reason <text>` moves the tier from human to
  auto. It passes a demotion with the trigger `list-item`, except a demotion for a design spec that
  stops for the human at stage B. It refuses past any other demotion and past a tier that the
  human set.
- `yesmerge tier set <pr> --to auto|human --reason <text> [--quote <words>] [--said-at <time>]`
  moves the tier in either direction. It is the human's route. Inside a Claude session the command
  runs only with a quote that passes the quote check of `yesmerge approve`, and the comment on the
  PR quotes the words.

Each move writes its row first. Then it makes the PR's labels show the new tier and posts a comment
that says why. A failed GitHub write leaves the row in place and is printed.

The gate's check `protected_paths` fails a tier-auto PR that changes a path of
`[guard] protected_paths` or the file that `[review] coding_standards` names. A change in place to
a markdown file under `[tiers] small_change_paths` is the exception, which the small-change check
judges. A change in place to the markdown file that `[review] coding_standards` names is such an
exception too, when no path of `[guard] protected_paths` holds the file. The check also fails a tier-auto PR that adds, removes or renames
`yesmerge.toml`, or that changes the table `[guard]` or `[tiers.human]`,
`[tiers] small_change_paths`, `[tiers] small_change_max_growth_bytes`,
`[tiers] approve_every_pr` or `[review] coding_standards`. The check prints the growth of each measured file. The
check reads no file named `README.md` or `__init__.py` as a protected path, in any folder and at
any size of change. *Task tiers* of the cycle standard says which of the changes that the check
passes are small.

When each protected change of a tier-auto PR is such an exception, the PR holds an event of the signal `protected-change`, at any size of
change. The check passes the PR only after the small-change check's `small` at that signal. The
event names each file as over or within `small_change_max_growth_bytes` bytes of growth. A feature or review_round checkpoint of a tier-auto PR runs the same measure on the PR's
files at the worktree's head, and prints an unanswered event. The checkpoint demotes the PR with
the trigger `list-item` when one protected change is no such exception, such as an added file or a
change to `yesmerge.toml`.

`yesmerge lease sweep` adopts each open PR that has no work item. It creates the work item with the
intake copied from the PR's one tier label, and prints a PR with no tier label or with two. It
writes the first tier row of a work item without a tier from the tier line of the item's open PR,
and prints a PR whose tier line or tier label refuses the row. With
`--tiers`, the sweep also repairs the labels of an open PR that show less attention than the work
item's tier, and posts a comment that names `yesmerge tier set`. It prints labels that show more
attention and leaves them. A work item that fails in the sweep is printed, the sweep goes on with
the others, and it exits 1.

Then the sweep cleans up the worktree of each branch whose work ended, in every project. The work
of a branch ended when the branch's newest work item closed with any outcome, or when its delivery
merged and no lease holds the item. The sweep leaves the primary checkout, a worktree whose branch has
no work item, and a worktree in which a live Claude session runs. A background session at rest whose
every lease the runner started, on a work item that closed, keeps no worktree: the sweep stops it
with `claude stop` first. Windows lets no process remove a folder in which another process works, so
the idle worker of a merged branch would keep its worktree there. Every other such worktree gets the
cleanup that the close of a merged delivery runs, which the section *Deliveries* describes. A
worktree of ended work that stays more than one day after its work ended goes to the `runner-errors`
log once, at level ERROR, with the reason it stays. `yesmerge complete` and `yesmerge resolve` still
clean up at once. Every other close of a work item leaves the worktree to the next sweep.

Last, the sweep marks the session of each worker archived, so that the sidebar of the Claude desktop
app does not list it, also while the worker runs or waits for the human. The runner marks a new
worker at its launch, so the sweep marks only a worker that the launch missed. The human finds the
workers that wait on the dashboard and with `/yesmerge:needs-me`. A worker is here a session whose
every lease the runner started. The mark is the file `archived.json` that the Claude app reads, in a
folder named by the session id beside each copy of the transcript. The sweep leaves out a session
that the human opened or renamed in the Claude app, which the app marks by the file
`custom-title.json` in that folder. The sweep also leaves out a session that the human unarchived,
whose mark says so. The mark carries a time ten years ahead, because the app ends a mark that is
older than the last change of the transcript. When the human opens the session in the app, the app
replaces the mark, and the session shows in the sidebar from then on. The transcript stays as it
was, and `claude --resume` still resumes the session.

## Deliveries

A delivery row records one attempt to merge and deploy a PR, from its start to its close. Its step
counts up: 0 prepared, 1 merged, 2 deployed, 3 migrated and 4 verified. Step 4 means that the probes
passed, or that the project names no `[deliver] verify`. In the second case, `yesmerge deliver` says
that no probe ran. A failed verification leaves the row at step 3. A row blocks the next merge of
its project from its merge until step 4. A blocking row is stuck when its merge lies further back
than the sum of the timeouts of the `[deliver]` steps in `yesmerge.toml`. Only one delivery of a
project opens at a time: the opening refuses while another delivery has a live owner process or
blocks.

- `yesmerge deliver <pr>` runs in the primary checkout and carries the PR's delivery as far as it
  goes. It opens the row, or resumes the PR's open row at its step, and refuses while another
  delivery's owner lives or while another delivery blocks. Before the merge it runs the gate at the
  PR's head, which it read live, and prints the table on a refusal. It then runs `[checks]
  precommit` and `[checks] tests` on the default branch merged with the head, in a scratch worktree
  made ready by the `[setup]` steps that `[deliver.merge_result]` names. A `precommit` of `"none"`
  runs nothing. This rerun is the check of
  the merged code before the merge, because YesMerge reads no CI result. When the head already
  contains the default branch, the merge result has the head's tree, which `yesmerge evidence run`
  tested at the head, so the command skips the rerun. The command also skips the rerun of a
  documentation-only PR. It writes the migration files of the head, reads the newest approval row
  again, and stops on a hold at any tier or on a missing yes at tier human. A refusal before the merge closes the row at step 0. It merges the
  evaluated head, and writes the row of the PR's escape line with step 1, as the paragraph after
  this list says. It keeps issue n of a `backlog/<n>` branch open after the merge, as the paragraph
  **The issue of the PR.** below says. It then runs `[deliver] deploy` with the merge commit in `YESMERGE_MERGE_SHA`
  and checks that the checkout's `HEAD` is the merge commit, runs `[deliver] migrate` for a PR that carries a
  migration, and runs `[deliver] verify`. The authorisation of the apply requires a merge less than
  two hours old, the gate's check `approval` passing at the PR's tier, the checkout on
  the default branch at the merge commit, as `origin` has it, every migration file present, and no
  other migration file changed or untracked. The verify command gets `YESMERGE_MERGE_SHA`, `YESMERGE_PREVIOUS_SHA` and
  `YESMERGE_DEPLOYED_AT`, prints `{"probes": [{"name": ..., "passed": ..., "detail": ...}]}` and
  exits 0 whenever its probes ran. Every probe passing writes step 4, and a failed probe keeps step 3
  with the result. The command exits 0 at step 4 and 1 otherwise.
- `yesmerge deliveries --json` prints every delivery of the project with its PR, its step, its
  times in local time and whether its owner process lives. It also prints the id of the blocking
  row and whether that row is stuck.
- `yesmerge complete <pr> --observed <text>` closes the PR's open delivery at step 4, with the
  observation as its note, and closes its work item as `completed`, which ends the item's
  open lease. It refuses a delivery below step 4, and names its step and any failed probe.
- `yesmerge resolve <pr> --reason <text>` closes the PR's open delivery with the reason. A merged
  delivery also closes its work item as `resolved`. A delivery that never merged closes alone, so a
  later delivery of the PR finds its work item open. The command refuses while the delivery's owner
  process lives, and while a merged delivery owes production a migration. `yesmerge deliver` applies the
  migration within two hours of the merge. After that, the session applies it by hand under the
  human's approval, and `--migration-applied` then closes the delivery.
- The close of a merged delivery runs the cleanup. The cleanup finds the branch's worktree through
  `git worktree list`, runs each `[teardown]` step there with its timeout, ends each process whose
  working folder lies in the worktree, removes the worktree and deletes the branch with
  `git branch -d`. The cleanup sends such a process SIGTERM, then SIGKILL after 5 seconds. The
  process that runs the cleanup, the processes that started it, and every process under a starter
  that runs in the worktree keep running. A worktree with changed or untracked files keeps the
  worktree, the branch, its processes and what the steps remove. A failure stops the cleanup, and the close stands.
  The command prints what the cleanup removed, what it left and why.
- A delivery whose merge broke production closes with `yesmerge resolve`. The fix of its cause then
  merges as an ordinary PR through the gate, with an escape line that names the PR of that delivery.
- `yesmerge awaiting` prints the blocking delivery with its step, its merge time and whether it is
  stuck, then each delivery owed a production check, the oldest merge first. It exits 1
  only when the blocking delivery is stuck.
- When a stuck delivery refuses `yesmerge deliver` of another PR, the refusal posts one comment on
  the stuck delivery's PR. A marker in the
  comment records that the comment exists.

**The issue of the PR.** Issue n of a `backlog/<n>` branch stays open while its merged PR still needs an
action, so that the issues that wait for issue n, and its parent, keep waiting.

- **At the merge**: The gate's check `issue_stays_open` refuses a PR whose title, body or commit message
  closes issue n, such as by a line `Closes #12`, and asks for `Issue: #12`. The check `manifest` refuses a PR that
  closes the parent that an added plan names.
- **With commands**: When the section "After the merge" of the PR body holds a command,
  `yesmerge deliver` posts one comment on issue n, `Merged in #<pr>.`, with each command.
  `yesmerge complete` then closes the issue.
- **Without commands**: `yesmerge deliver` closes issue n as completed at step 4, after a comment that
  names the PR.
- **After `yesmerge resolve`**: For a merged delivery below step 4, each command becomes a
  `human-action` sub-issue of issue n, and issue n closes at its last sub-issue. Without a command,
  and at step 4, `yesmerge resolve` closes issue n with the reason.
- **After a merge outside `yesmerge deliver`**: The supervisor step files the commands in the same way,
  or closes issue n.

An issue with an open sub-issue stays open in every case. A closed issue stays closed, such as an issue that
you closed by hand. It gets no comment and no sub-issue, and each command that
YesMerge files then becomes a `human-action` issue without a parent. A failed GitHub call in `yesmerge deliver`
prints a note with the command of the step by hand, and stops nothing. In `yesmerge complete` and
`yesmerge resolve`, such a failure leaves the delivery open for a rerun.

*Terms* of the cycle standard defines the escape PR and the escape line, and the `escape-line`
skill gives the line's forms and causes.
`src/yesmerge/domain/escapes.py` parses the line. The gate's check `escape_line` fails at every tier
an escape PR without the line, a line that does not parse, a body with two escape lines, a line that
names the PR itself, a line that names a PR of this repository in the form `<owner>/<repo>#<n>`,
and a line that names a PR of this repository that never merged. The check reads no PR of another
repository. A PR that is not an escape PR passes without the line. `yesmerge deliver` writes the line
into the table `escapes` in the transaction of step 1, from the body that the gate read, or from
the body that GitHub returns for a PR that merged before the gate ran. A line with a problem at that point is printed and writes no row.

`yesmerge escapes [--days N]` prints the rows of `escapes` of the project of the current checkout
whose escape PR merged in the last N days, 28 by default. The command prints the repository and the
period, then the count of repairs, of escapes and of `Escape. None.` lines. When a delivery of the
project merged a PR in the period, the command then prints the escape rate per tier. The line of a
tier counts the PRs that merged in the period, the escapes that name one of those PRs as the causing
PR, whenever the repair merged, and the PRs that at least one escape names. The rate is the share of
the PRs that at least one escape names. The period thus counts the merge of the causing PR, not the
merge of the repair. A PR merged near the end of the period has had little time to show its escapes. When the period holds an
escape, the command then prints the escapes per cause, the largest count first, per stage, and per
tier of the causing PR, then one line per escape, the newest first. The tier of a causing PR is the
current tier of the project's work item that carries the PR. A causing PR without a work item, or
whose work item holds no tier, shows the tier `unknown`.

`yesmerge escapes trace <causing pr> --repair <repair pr>` prints what the worker of an escape PR
reads to choose how the review met the defect. The causing PR must have merged, and the command
reads its work item, GitHub and the git of the primary checkout. The command prints three parts:

- The rounds of stage E of the causing PR, oldest first: each round's number and head, and the
  vendor, the role and the status of each run.
- The findings of the causing PR whose comment sits on a file that the repair changes, and the
  findings in the conversation. Each line gives the round, the vendor, the file and the line, the
  score, the gate that the finding failed or `accepted`, the fix and the comment's URL.
- Each line that the repair removes or changes, at the repair's merge base, with the commit that
  `git blame` names. The line says whether that commit is a commit of the causing PR that the head
  of its newest round 1 holds, a later commit of the causing PR, or a commit of another PR. A file
  to which the repair only adds lines shows `only added lines`.

Blame alone does not show whether a review read the defect. A line that a later commit only moved
counts as written by that commit, so the worker reads the commit before judging the review.

`yesmerge escapes classify <review class> <repair pr>... [--finding <url>]` writes the review class
on the rows of `escapes` whose escape line names none, such as a line from before the review class.
The command takes the repair PRs of the project of the current checkout. The classes `declined` and
`fix-incomplete` take `--finding` with the URL of the comment on the causing PR that named the
defect, and then one repair PR. The command checks the class and the URL by the rules of the escape
line. A row that holds the same class and URL prints `already recorded`. The command refuses a
repair PR without a row, a row of the line `Escape. None.` and a row that holds another class. A
refusal of one repair PR writes no row.

## Approvals and holds

A yes is the human's approval of a PR, and a hold is the human's word to stop its merge. Each is
one row of the PR's work item, and the row of the newest words decides whether a yes stands. Each
command acts on the project whose repository holds the current folder.

The quote check finds the human's message behind the words an agent quotes. The whole message
must equal the quote, with each run of whitespace read as one space. The human typed it in the
last 24 hours, in an interactive session. A message of the session that runs the command counts,
whatever folder the session stood in. So does a message that a forked session copied from its first
session, when the forked session runs the command. A message of another session counts only in a
checkout of the command's projects. These projects are the current folder's project and the project
of each PR or issue that the command names. The refusal of a message of another session names its
folder. A message typed while the model worked counts. A message of a background session never
counts. When the words are several messages, the refusal lists the time of each, and
`--said-at <time>` names one.

- `yesmerge approve <pr>... --quote <words> [--said-at <time>]` records the yes of one message on
  every PR it approved, with each PR's head read live from GitHub. A PR is a number of the current
  folder's project, or `<owner>/<repo>#<number>` of another registered project, so one command
  records one yes on PRs of several projects. It refuses words already
  recorded as the yes of another set of PRs, and words said no later than the newest hold of a PR.
- `yesmerge hold <pr>... [--quote <words>] [--said-at <time>]` records a hold of each PR whose
  newest row is not a hold. The hold carries the human's words when the quote finds one message,
  newer than the PR's newest row. Otherwise it carries the session that ran the command, from
  `CLAUDE_CODE_SESSION_ID`, and the time of the command, so the hold always stands. Once the
  project has a delivery row, it says whether the PR has no open delivery, an open delivery, which reads
  the approval right before its merge call, or merged, which a hold cannot undo.
- `yesmerge approval show [<pr>] --json` prints the state of the PR, `none`, `approved` or `held`,
  with its newest yes and its newest hold. Without a PR it prints the same for every open work item
  that holds a row. It makes no GitHub call.

`yesmerge tier promote` refuses a PR whose newest yes or hold is a hold.

`yesmerge answer <number> --quote <words> [--said-at <time>]` gives a worker your answer to its
decision brief. The command checks the quote as `yesmerge approve` checks it, posts your whole message
on issue or PR `<number>` of the current folder's project, and records the comment in the table
`human_answers`. `<number>` can also be `<owner>/<repo>#<number>` of another registered project. The
quote check then also finds your message in the checkouts of both projects. An agent posts the comment, so only the recorded row proves that the
comment holds your words. `yesmerge comments` and the prompt of a resumed worker mark such a comment
`the human, checked by yesmerge answer`, while its text stays as the command posted it.

## Backlog

A backlog item is a GitHub issue with the label `backlog` and a body of three fields: `**Why:**`,
`**Where:**` and `**Source:**`, each followed by its text. An optional fourth line after the Source
line, `**After:** #125, #150`, names the issues and PRs of the same repository that the issue waits
for. Each `yesmerge backlog` command acts on the repository of the project that holds the current
folder. `yesmerge backlog done` also takes an issue of another registered project. The commands
write only GitHub issues, and read the issue live before they write.

Each runner pass first gives the label `backlog` to each open issue that carries a tier label,
removes the issue's tier labels, and prints one line for each such issue. A PR keeps its tier label.

When the project's backlog switch is on, each runner pass starts one backlog issue, the oldest that
has no PR and no open work item. An issue with an After line starts
once no item that the line names is still open. The worker's prompt names each item and how it
closed, and marks `undone` an item that ended without its work, such as an issue closed as not
planned. The worker then builds the issue or drops it. The Tasks tab reads `Waits for #125` while
#125 is open.

The runner starts no worker on a branch whose PR merged. So an open issue without sub-issues whose
PR merged and whose delivery closed, such as an issue that a worker opened again, cannot start. `yesmerge
board` prints the state of such a sub-issue as `cannot start`, and the Tasks tab reads `Blocked`.
While the backlog switch is on, the next runner pass replaces the issue by a new issue:

1. The pass files a new issue with the same title, body, labels and parent. The line
   `**Replaces:** #125` of its body tells the worker to read the old issue, and to build only the
   steps that are left. A worker that finds no step left drops the new issue. The After line of the
   new issue names the old issue, so no worker starts on the new issue before step 4.
2. The pass copies the human's newest yes or hold on the old issue to the new issue, with its words,
   its time and its items. A yes on only the merged PR covers no later PR, so the pass copies no such
   yes.
3. Each issue that waited for the old issue then waits for the new issue.
4. The pass closes the old issue as completed, with a comment that names the new issue.

When a step fails, the pass prints and logs the failure, and the next pass goes on with the same new
issue. The pass replaces an issue only while the branch has no open work item, and while no label,
`Not before:` line, sub-issue or After line holds the issue. So the label `hold` keeps an issue that
you opened again only for a discussion. The pass replaces no sub-issue of a parent in another
repository. For such an issue, file the steps that are left as a new issue, then run
`yesmerge backlog drop <issue> --reason "<why>" --replaced-by <the new issue>`.

The list "GitHub issues and labels" of *The records* of `docs/architecture.md` says what each label
means.

- The runner never starts an issue that carries the label `hold`.
- The runner never starts an issue that carries the label `human-action`. The Tasks tab lists that
  issue in Needs you as `Your step`, once no item of the issue's After line is still open.
- The runner never starts an issue whose body has a line `Not before: YYYY-MM-DD` before 00:00 of
  that local date. The runner never starts an issue whose line reads `Not before: YYYY-MM-DD HH:MM`
  before that local time. The runner reads the line with Python's `datetime.fromisoformat`, which
  reads other ISO 8601 forms too. The runner never starts an issue whose `Not before:` line
  `datetime.fromisoformat` cannot read, and the Tasks tab names that line.
- The work item of a backlog issue starts without a tier. The first `yesmerge` command that names
  the issue's PR writes the first tier row from the tier line of the PR body, and refuses a body
  without a tier line and a PR whose one tier label differs from the tier line. The Tasks tab
  shows no raised hand on the row until then.

- `yesmerge backlog file --title <t> --why <w> --where <p> --source <s> [--label <l> ...] [--after <n> ...] [--from-pr <n>] [--not-before "<YYYY-MM-DD HH:MM>"] [--json]`
  opens the issue with the label `backlog`, and with each label that `--label` names, in one option or
  in several. `--after` writes
  the After line. `--from-pr` writes the line `**From:** #<n>` after the Source line, and without
  the option the command names the open PR of the current branch, when the branch has one.
  `--not-before` writes the line `**Not before:** YYYY-MM-DD HH:MM` in local time, before which the
  runner starts no worker on the issue. The command then measures the signal `sequence` of the
  direction check on the files of the Where line, and opens at most one direction issue, on the
  first file where the signal fired. It prints
  `filed <owner>/<name>#<n>: <title> (<labels>)`, or `{"number": <n>}` with `--json`. The why may span several lines. The title, the where, the source and the label must each
  be one line.
- `yesmerge backlog after <issue> --on <n> [<n> ...]` replaces the After line of the issue,
  `yesmerge backlog after <issue> --add <n> [<n> ...]` adds the items to the line and keeps its
  other items, and `yesmerge backlog after <issue> --clear` removes the line. It prints
  `<owner>/<name>#<n> waits for <the items>`.
- `yesmerge backlog seen <issue> --source <s> [--detail <d>]` adds the line `- <local date>, <source>`
  under a `## Recurrence` heading of the body, and posts the comment `Seen again via <source>.`,
  with `Report: <detail>` when a detail is given. A second recurrence from the same source on the
  same local day writes nothing.
- `yesmerge backlog drop <issue> --reason <r>` posts `Dropped: <reason>`, then closes the issue as not planned.
  It also closes the open work item of the issue's backlog branch, and discards the uncommitted
  edits of the branch's worktree, so that the sweep removes the worktree.
- `yesmerge backlog done <issue>` closes an issue with the label `human-action` once your step is
  done, as Mark my step done of the Tasks tab closes it: the issue as completed, the open work item
  of its backlog branch, and its parent once every sub-issue closed. Like `backlog drop`, it
  discards the uncommitted edits of the branch's worktree. `<issue>` is a number of the
  current folder's project, or `<owner>/<repo>#<number>` of another registered project. The command
  refuses an issue without the label `human-action`, and closes nothing.
- `yesmerge backlog picks <issue> <the findings file> --picked [<id> ...]` records the human's picks
  of a checkup. The issue is the open issue titled `Checkup of the project`. The findings file is
  YAML, with one entry under `findings:` per finding: `id`, such as `F1`, `title`, `dimension` and
  `kind`. `dimension` is one of `tests`, `structure`, `standards gap`, `instruction documents`,
  `toolchain` and `reliability`, and `kind` is `quick win` or `long run`. The command writes one
  line per finding to the log `checkup-picks`, with whether `--picked` names the finding. It then
  posts the comment `The picks of the checkup: <the picked ids>. Not picked: <the other ids>.`. Each
  list follows the order of the findings file, and an empty list reads `none`. The command refuses
  each of these before any write:
  - a field other than `id`, `title`, `dimension` and `kind`
  - a dimension or a kind outside its list
  - an id that is not `F` and a number, and an id that two findings share
  - a picked id that the file lacks
  - an issue that is closed or has another title

`seen`, `drop`, `after`, `not-before`, `done` and `picks` refuse the number of a PR. `file` and `after` refuse, before any write, an After line that names the issue itself, a number
that is no issue or PR of the repository, or an item whose own After lines lead back to the issue.

### The checkup

The checkup issue is the backlog issue titled `Checkup of the project`. The section *Filing the
checkup issue* of the `project-checkup` skill gives the command that files it with your three
answers: the stage of the project, what hurts most today, and the improvement work that you accept.
The runner starts its worker as any other backlog issue. The title sends the worker to the
`project-checkup` skill in place of stages B to G, so an issue that you rename loses the checkup.

The worker measures the project, reads it along six dimensions, and ends with a decision brief:

- at most five quick wins and three long-run investments, each with an id such as `F1`, its
  evidence, its cost, its benefit and its one PR
- the tier calibration, each proposal with an id such as `C1`: an own item at `human` for each
  risky folder without tests or without measured coverage, and whether `approve_every_pr` stays on

Answer with the ids that you pick. The worker runs `yesmerge backlog picks`, then files one task
per picked finding, and one task for the picked proposals, as sub-issues of the checkup issue. The
checkup issue closes when its last sub-issue closes. When you pick nothing, the worker closes the
checkup issue.

## Work on the tool

```bash
uv sync
uv run pre-commit install
YESMERGE_DB=/tmp/yesmerge-dev.db uv run yesmerge doctor
uv run pytest               # the default run, on one core
uv run pytest -n auto       # the default run on every core, as the [checks] tests command runs it
uv run pytest -m contract   # the origin modules against this machine's live system
```

A test run gets an empty home folder of its own, except a run whose mark expression is exactly
`contract`. That run keeps the real home folder, because the contract tests read the `gh` sign-in,
`~/.claude` and `~/.codex`.

The job `tests` of `.github/workflows/tests.yml` also runs the contract tests of the process readers,
`tests/test_processes.py` and `tests/test_file_holders.py`, on Linux and on Windows. These tests
need no sign-in.

The tests of the Go sample need Go, and the tests of the strip geometry in the add-on insights need
Node. On a machine without the program on the PATH, these tests skip, and the rest of the suite
still runs.

A command run from a clone may read the real database file, as `yesmerge sql --readonly` does. A
command run from a clone refuses to write the real database file or the files beside it. The one
exception is the lock of the GitHub writes, `~/.local/state/yesmerge/github-writes.lock`, which
every process shares. Set `YESMERGE_DB` to a file of its own for such a command.

A dashboard on another file than the real database, such as a copy for a stage-D check, marks
itself as a test copy. Each page title starts with `[test copy]`, and a banner at the top of each
page names the file. The banner also gives the time at which the file system created the file, on
a system that keeps that time, such as macOS. The buttons of such a dashboard still act on GitHub
and on the real sessions of the machine.

## Terms

- last turn-end line: the newest turn-end line of a session, except that a later `GATE: reply` keeps
  an earlier `GATE: decision`, `GATE: hold` or `GATE: approval #<n>`.
