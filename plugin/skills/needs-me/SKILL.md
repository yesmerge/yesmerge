---
name: needs-me
description: >-
  Use when the human asks what waits for them, in words such as "what needs me" or "which tasks
  wait for me", or types `/yesmerge:needs-me`. Use it also when the human picks a task of that list
  to open its session, or says that a step of the list is done. The skill owns how to list the
  waiting tasks of every YesMerge project, how to open a task's session, how to replace an issue
  that cannot start, and how to close a step of the human.
---

# The tasks that wait for the human

## List the tasks

1. Run `yesmerge inbox --all --json`.
2. Show every entry of `tasks`, each under the heading of its project, `row.repo`, and its plan,
   `row.plan`. A task with an empty `row.plan` goes under a heading of its project alone. Keep the
   order of the output: the heading of the first task comes first, and the tasks below each heading
   keep their order.
3. Number the tasks in one sequence through all the headings, so that the human can pick a task by
   its number. Write for each task:
   - `row.title`, as a link to `row.status_url` when the address is not empty
   - `row.status.label` and `row.status.detail`
   - the number of entries of `row.unblocks`, as the number of tasks that wait for this task
   - what the task asks of the human, in one sentence from `whole_ask`
4. Write each entry of `problems` as one line with its project, because the list can lack tasks of
   that project.
5. End the turn with `GATE: reply`.

## Open the session of a task

1. Read `interactive_session` of the task. When it is set, that session already works on the task, so
   skip the steps below. When its `calling` is true, tell the human that this session carries the
   task. Otherwise give the human its `remote_control_url`, or its `session_id` when the link is
   null, and ask them to answer there.
2. Run `yesmerge inbox open <task>`.
3. When the command refuses because the worker is in the middle of a turn or of a job, ask the
   human before you add `--interrupt`. The flag ends the turn and the job. Show the human every
   other refusal.
4. When the command opened the session, tell the human that the session is open in the Claude app of
   the computer that runs YesMerge. When the command printed a `claude --resume` command instead,
   ask the human to run that command in a terminal of that computer.

## Replace an issue that cannot start

A task whose `row.status.detail` says that its PR merged is an open issue that no worker can continue.
When the human picks such a task, take these steps in place of opening its session. Run each command in
the folder `primary_checkout` of the task.

1. Read the issue with `yesmerge comments <issue>`, and find the steps that are still to do.
2. File these steps as one new issue with `yesmerge backlog file`. When `row.plan` is not empty, add
   `--parent <the number that row.plan starts with>`, such as `--parent 41` for the plan
   `#41 Move the shop`.
3. Run the `yesmerge backlog drop` command that `row.status.detail` names, with the number of the new
   issue.
4. Give the human the link of the new issue.

## Close a step of the human

A task whose `row.status.label` is `Your step` has no session. After the human says that the step is
done, run `yesmerge backlog done <task>`.

## Terms

- `<task>`: the `task` of the entry in the output of `yesmerge inbox --all --json`, such as
  `acme/widget#45`.
- `<issue>`: the `row.issue` of the entry.
