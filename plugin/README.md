# The plugin yesmerge

The plugin `yesmerge` brings the development cycle of YesMerge into Claude Code. It acts only in a
project whose `.claude/settings.json` enables `yesmerge@yesmerge`.

## What the plugin needs

The plugin needs the `yesmerge` program, which a plugin cannot install. Install the program first,
such as with `uv tool install yesmerge`. Each hook looks for the program on `PATH`, then in
`~/.local/bin/`. When neither place holds it, the guard refuses every tool call that it judges, and
prints why. Each other hook prints the reason and does nothing more.

## What the plugin holds

- 10 skills, such as `yesmerge:clean-code-review`. Claude Code loads a skill when a step of the
  development cycle names it. It loads `yesmerge:needs-me` when you ask what needs you.
- 3 output styles: `yesmerge:yesmerge-standards` holds the three standards of YesMerge,
  `yesmerge:yesmerge-reader` holds the writing standard and the coding standard, and
  `yesmerge:plain-writing` holds the writing standard.
- 4 hooks, each run by the script `hooks/yesmerge-hook`.

## What each hook runs

| Event | Command | What it does |
|---|---|---|
| `PreToolUse` of Bash, Monitor, Edit, Write, MultiEdit and NotebookEdit | `yesmerge hook guard --plugin` | judges the tool call by the guard's rules, and logs the verdict |
| `Stop` | `yesmerge hook stop` | checks the line that ends the turn, logs the turn end, and sends the notice of a turn that waits for you |
| `SessionEnd` | `yesmerge hook session-end` | ends the session's lease on its branch |
| `MessageDisplay` | `hooks/message_display_hook.sh` | puts the local time above each message that you see |

The guard stops some tool calls on purpose, such as a push to the default branch or an edit that
disables this plugin in the project's `.claude/settings.json`. You install the plugin to get these
stops.
In the default mode, a stopped call runs once the session confirms the warning with the code that
the guard prints. The guard refuses a few calls every time, and only you can run them.

The guard and the `Stop` hook read and write the database of YesMerge on your machine, in
`~/.local/state/yesmerge/`. They read git in the project's checkout.

## What the plugin sends

Only the `Stop` hook sends anything, and only at a turn that waits for your yes or your decision. It
sends one notice per waiting item, on these channels:

- **Desktop banner**: a banner in the macOS Notification Center, shown through `osascript`. It holds
  the repository, the PR or the issue that waits, and the session's title.
- **Slack message**: the same text, posted to a Slack incoming webhook, with a button that opens the
  PR or the issue and a button that opens the session in the Claude app.
- **ntfy message**: the notice's class and the repository as the title, the first line of the text,
  a priority, and the page that a tap opens, posted to an ntfy topic.

The banner needs no setting. Each other message goes out only when a setting names its address:

- The Slack message takes the first of these that is set: the environment variable
  `YESMERGE_SLACK_WEBHOOK_URL`, then `SLACK_YESMERGE_WEBHOOK_URL` in the file that
  `[attention] webhook_env_file` of the project's `yesmerge.toml` names, then the same variable in
  the machine's notices file, then a variable of `[attention] webhook_variables` in the project's
  file.
- The ntfy message takes the first of these that is set: the environment variable
  `YESMERGE_NTFY_TOPIC_URL`, then a variable of `[attention] ntfy_variables` in the project's file,
  then `NTFY_TOPIC_URL` in the machine's notices file.

The machine's notices file is `[notices] environment_file` of `~/.config/yesmerge/config.toml`, by
default `~/.config/yesmerge/notices.env`. The plugin sends nothing else.

## How to remove it

Run `claude plugin disable yesmerge@yesmerge` to turn the plugin off in a project.
Run `yesmerge uninstall` in a terminal to remove the plugin with the rest of YesMerge from the
machine.
