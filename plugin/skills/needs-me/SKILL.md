---
name: needs-me
description: >-
  Use when the human asks what waits for them, in words such as "what needs me", or "which tasks
  wait for me", or types `/yesmerge:needs-me`. Use it also when the human answers a task of that
  list, or asks to open a task's session. The skill owns how to list the waiting tasks of every
  YesMerge project, which command records the human's answer to each kind of ask, and how to open a
  task's session.
---

# The tasks that wait for the human

## List the tasks

1. Run `yesmerge inbox --all --json`.
2. Show every entry of `tasks`, each under the heading of its project, `row.repo`, and its plan,
   `row.plan`. A task with an empty `row.plan` goes under a heading of its project alone. Keep the
   order of the output: the heading of the first task comes first, and the tasks below each heading
   keep their order.
3. Number the tasks in one sequence through all the headings, so that the human can answer with a
   number. Write for each task:
   - `row.title`, as a link to `row.status_url`
   - `row.status.label` and `row.status.detail`
   - the number of entries of `row.unblocks`, as the number of tasks that wait for this task
   - the text of `whole_ask`
4. Write each entry of `problems` as one line with its project, because the list can lack tasks of
   that project.
5. End the turn with `GATE: reply`.

## Record an answer

Take these steps for each task that the human answers.

1. Run `yesmerge inbox --all --json` again, and find the task by its `task`. When the task is gone,
   or its `whole_ask` changed since you showed the list, tell the human so, and record nothing.
2. Read the ask of the task from `row.asks[0].item.ask`. When `row.asks` is empty, the ask is
   `row.status.label`.
3. Go to step 4 when the table there gives `yesmerge approve` or `yesmerge backlog done` for the
   answer. At every other answer, check these two cases first, in their order. In either case, a
   launch cannot bring the answer to the worker.
   - **A live session**: When `interactive_session` is set, that session carries the task. When its
     `calling` is true, the session is your own, so tell the human that this session carries the
     task, and act on the answer here. Otherwise give the human the session's `remote_control_url`,
     or its `session_id` when the link is null, and ask them to answer there. Skip step 4.
   - **A held PR**: When `row.asks[0].item.held` is true, open the task's session, as *Open the
     session of a task* says, and ask the human to answer there. Skip step 4.
4. Do what the table gives for the ask and the answer:

   | The ask | The human's answer | What you do |
   |---|---|---|
   | `Approve the spec`, `Approve the implementation`, `Decide a demoted PR` | a yes | run `yesmerge approve <repository>#<pr> --quote "<the human's whole message>"`, then deliver the PR as stage G says, from the task's `primary_checkout` |
   | `Approve the spec`, `Approve the implementation`, `Decide a demoted PR` | a request for changes | run `yesmerge answer <repository>#<pr> --quote "<the human's whole message>"`, then launch the worker |
   | `Decide`, with an issue or a PR | the decision | run `yesmerge answer <task> --quote "<the human's whole message>"`, then launch the worker |
   | `Decide`, without an issue and a PR | any answer | open the task's session, and ask the human to answer there, because no issue and no PR can take the answer |
   | `Look`, `Look — nobody is driving it`, `Look — you answered it in another session`, with an issue or a PR | the worker goes on | launch the worker |
   | `Look`, `Look — nobody is driving it`, `Look — you answered it in another session` | every other answer, and every answer to a task without an issue and a PR | open the task's session, and ask the human to answer there |
   | `Your step` | the step is done | run `yesmerge backlog done <task>` |

5. Tell the human in one line what you recorded, and which tasks of the list still wait.

**Launch the worker.** Run
`cd <the task's primary_checkout> && yesmerge runner launch <the task's row.branch>`. When the
command refuses, show the human the refusal, and offer to open the task's session, in which the
human can carry on the task.

## Open the session of a task

1. Run `yesmerge inbox open <task>`.
2. When the command refuses because the worker is in the middle of a turn or of a job, ask the
   human before you add `--interrupt`. The flag ends the turn and the job. Show the human every
   other refusal.
3. When the command opened the session, tell the human that the session is open in the Claude app of
   the computer that runs YesMerge. When the command printed a `claude --resume` command instead,
   ask the human to run that command in a terminal of that computer.

## Terms

- `<task>`: the `task` of the entry in the output of `yesmerge inbox --all --json`, such as
  `acme/widget#45`.
- `<repository>` and `<pr>`: `row.repo` and `row.pr` of the same entry.
