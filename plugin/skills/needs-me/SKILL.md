---
name: needs-me
description: >-
  Use when the human asks what waits for them, such as "what needs me", or types
  `/yesmerge:needs-me`. Use it also when the human picks a task of that list, or says that a step of
  the list is done.
---

# The tasks that wait for the human

## List the tasks

1. Run `yesmerge inbox --all --tree`, and show its output word for word, as markdown.
2. Write "Reply with a number to open it.", and end the turn with `GATE: reply`.

## Open the session of a task

1. Run `yesmerge inbox open <task>`. When the command refuses, tell the human why, and stop. Add
   `--interrupt` only after the human's yes, because the flag ends the work that the worker does now.
2. Turn on Remote Control with the Claude app's tool `set_remote_control`. The session's id in the
   app is `local_`, then the id that the command printed. When the app refuses because the session is
   not active, send the session a message with the app's tool `send_message` that asks only for its
   last `GATE:` line again. The message starts the session. Then turn on Remote Control again.
3. Rename the session with the app's tool `set_session_title` to
   `<repository name> <task name> <status> · <title>`, such as `widget #45 Approve · Add a dark theme`.
4. Run `yesmerge inbox --all --tree` again, and give the human the `📱 open` link of the task.

## Close a step of the human

A task with the status `Your step` has no session. When the human says that the step is done, run
`yesmerge backlog done <task>`.

## Terms

- `<task>`: the repository and the name of the task in the list, such as `acme/widget#45`, or
  `acme/widget:fix-login` for a branch.
