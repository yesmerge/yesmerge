---
name: needs-me
description: >-
  Use when the human asks what waits for them, in words such as "what needs me" or "which tasks
  wait for me", or types `/yesmerge:needs-me`. Use it also when the human picks a task of that list
  to open its session, or says that a step of the list is done. The skill owns how to list the
  waiting tasks of every YesMerge project, how to open a task's session and
  connect it to the phone, and how to close a step of the human.
---

# The tasks that wait for the human

## List the tasks

1. Run `yesmerge inbox --all --tree`.
2. Show the output word for word, as markdown outside a code block. Add no summary of a task, because
   the human reads the list on a phone.
3. Below the list, write "Reply with a number to open it." when the list holds a task.
4. End the turn with `GATE: reply`.

## Open the session of a task

The human picks a task by its number in the list, or in other words, such as "open the phone sync".
A task whose status is `Your step` has no session. For such a task, take only step 1 and step 6.

1. Run `yesmerge inbox show <task>`, which prints what the task asks.
2. Run `yesmerge inbox open <task>`.
   - When the command refuses because the worker is in the middle of a turn or of a job, ask the
     human before you add `--interrupt`. The flag ends the turn and the job.
   - When the command refuses because another session works on the task, take the steps below on the
     session that the refusal names.
   - When the refusal says to answer the task here, tell the human that this session carries the task,
     and skip the steps below.
   - Show the human every other refusal, and skip the steps below.
   - When the command printed a `claude --resume` command, ask the human to run the command in a
     terminal of the computer that runs YesMerge, and skip the steps below.
3. Call the tool `set_remote_control` of the Claude desktop app with `enabled` true and with
   `local_` before `<session id>` as its `session_id`. The pick of the human asks for this
   connection. When this session has no such tool, tell the human that the task's session is open only
   on the computer, and go on to step 6.
4. Call the app's tool `set_session_title` with the title
   `<repository name> #<number> <status> · <title>`, such as `widget #45 Approve · Add a dark theme`.
   Take the title of the task as the list shows it. Write the branch in place of `#<number>` for a
   task that the list names by its branch. The phone's list of sessions shows only the title
   of the session.
5. Run `yesmerge inbox show <task>` again, which now prints the Remote Control link. When it prints
   `none`, read `remoteControlState` with the app's tool `get_session`, and tell the human the state.
6. Tell the human what the task asks in at most two sentences. When `yesmerge inbox show` printed a
   link, give it as `[📱 open](<the link>)`. Without a link, ask the human to answer in the session
   on the computer, or, for a `Your step` task, to say here when the step is done.

## Close a step of the human

After the human says that the step of a `Your step` task is done, run `yesmerge backlog done <task>`.

## Terms

- `<task>`: the repository that heads the task in the list, then the name that follows the task's
  number. Write `acme/widget#45` for the name `#45`, and `acme/widget:fix-login` for a branch, such as
  `fix-login`.
- `<session id>`: the id that `yesmerge inbox open` prints.
