---
name: messages-to-the-human
description: >-
  Use at every stop for the human and at the close of a task: before you write a decision brief,
  an approval request or a completion note, and before you end a turn at `GATE: hold`. The skill
  owns the parts and the order of each of these messages.
---

# Messages to the human

Start each message part on a paragraph of its own, with its name in bold. A message part is a part
of the decision brief, such as **Decision**, or one of *The task*, *What changed*, *Decisions I
made* and *Links*. Split a message part of more than three sentences into paragraphs of at most
three sentences.

**Link check.** Write each decision brief, approval request and completion note into a temporary
file. Run `yesmerge links check <the message file>`, and fix each link that the command names. Then
send the message.

## The decision brief

The decision brief is the message with which an agent stops for a decision that only the human
can make. After the answer `change` of a challenger or the report of a judge, write the parts
that the `direction-check` skill gives. In every other case, write the five parts in this order:

1. **Decision**: two sentences. The first sentence says what you ask the human. The second
   sentence says which job of the task still runs, such as a test suite, or that nothing runs.

   > Choose how [PR #123](https://github.com/<owner>/<repo>/pull/123) goes on. Nothing runs until
   > you answer.

   When the brief asks more than one question, give the number of questions in the first
   sentence. Number the questions below the two sentences, and say which of the questions the work
   waits for.
2. **Background**: what the human needs to understand the choice. Say what the task is about,
   what goes wrong today, and why you cannot decide yourself. Give one example, such as a case that
   happened or a text before and after the change. When a signal led to a brief outside stage F,
   such as three failed fixes, write also the lines of *Why it waits for you*.
3. **Options**: one numbered item for each option, with the option's name in bold. Give each
   option two sentences: what the option is, and what the option costs. Add the option "do
   nothing" to every brief.
4. **Recommendation**: the option that you recommend, and why. Say how sure you are that the
   option is right, in one word of this list: unlikely, likely, very likely, almost certain.
5. **Evidence**: what proves the background and the recommendation, such as numbers, log lines,
   query results and links. Quote each log line and each query result word for word, in a block
   quote. Put the history of the work, such as each earlier run of the challenger, in a comment on
   the PR, and leave the history out of the brief.

In a decision brief at stage F, write the lines of the approval request that the yes rests on,
directly below the part **Decision**. These lines are *Why it waits for you*, *The report of the
run*, *Requirements left out*, *What the yes also covers*, the same-vendor line and the UI
walkthrough. The human's answer to such a brief can also be the yes on the PR.

In a decision brief that asks the human to approve or to file a plan, write the lines of the
bullet **Plan item** directly below the part **Decision**.

After the human answers, write one line that says what you will now do. Then do the work.

## The approval request

The approval request is the message with which an agent asks for the human's yes on a PR that
leaves the human nothing to choose. Open the approval request with one line that names the PR,
then the PR's full title in quotation marks, then the task's issue. The line then says that
the PR waits for approval.

> [PR #123](https://github.com/<owner>/<repo>/pull/123) "Drop the `--json` flag of `yesmerge board`"
> of issue [#45](https://github.com/<owner>/<repo>/issues/45) waits for your approval.

Below the opening line, write these lines, in this order:

1. the parts *The task* and *What changed*
2. the lines of *Why it waits for you* and of *The report of the run*
3. the lines of *Requirements left out*
4. the lines of *What the yes also covers*
5. the same-vendor line: when every reviewer of stage E ran on a model of your own vendor, such as
   Anthropic, one line that says so

   > Every reviewer of stage E ran on an Anthropic model, so no model of another vendor read the
   > PR.
6. the UI walkthrough: when the PR changes what the UI shows, the link of each changed page,
   `http://localhost:<port>/...`, where `<port>` is the port of the stage-D server. Under each
   link, write what changed on the page, with the link of each screenshot of the change on the PR.
7. the lines of *Issues that need the human*
8. the parts *Decisions I made* and *Links*

## The completion note

The completion note is the message with which an agent closes a task. Write these lines, in this
order:

1. the opening line. At tier auto, the opening line gives the effect of the change, then the link
   of the PR. At tier human, the opening line says that the PR is merged and deployed, with the
   link of the PR.

   > `yesmerge board` now runs without the `--json` flag:
   > [PR #123](https://github.com/<owner>/<repo>/pull/123).
2. the lines of *Requirements left out*
3. the lines of *Issues that need the human*
4. at tier human, the parts *Decisions I made* and *Links*

At tier human, write in items 2 to 4, from *Requirements left out* to *Links*, only what came after
the human's yes, such as a decision after the yes.

When the task ends without a PR, such as after `yesmerge backlog drop`, write the note as one line
that says why. Add the link of each issue that the task filed or waits for.

When the task filed the tasks of a plan, add the lines of the bullet **Plan item** to either
form of the note.

## The lines and the parts of the messages

### The task

Write two or three sentences on what goes wrong without the PR, from the body of the task's issue.
When the issue has a parent issue, add the goal of the parent issue in one sentence, with its link.

### What changed

Write one or two lines that say what an agent or the human does or sees differently after the
merge.

> A worker now asks you before it leaves out a requirement of its issue.

When the PR changes an instruction file, such as a skill or an LLM prompt, add one example of a
case that ends differently after the change.

### Why it waits for you

Write one line for each reason that the PR waits for the human's yes. Read the reasons in the PR's
tier line, in each comment "Tier demoted" on the PR, and in `[tiers] approve_every_pr`.

- **Tier line**: Quote the item of the tier-human list, and name the file or the command of the
  diff that matches the item.
- **Secret**: For item 7, "the value of a secret", of the tier-human list: when the tier line or a
  demotion names the item, add one sentence to that reason's line. Name the secret, the code line
  that reads it, each place that gets its value, and what the code prints about it.
- **Demotion**: Name the command that demoted the PR, such as `yesmerge challenge pr`. Then name the
  signal, and say in plain words what fired the signal. For the signal `protected-change`, say that
  the PR edits an existing process document, link the document, and name the small-change check.
- **Every PR**: For a PR at tier auto while `approve_every_pr` is true, say that `approve_every_pr`
  holds the PR for the human's yes. Say also that, if `approve_every_pr` were false, the PR would
  merge without the human once the other checks of `yesmerge gate check` pass.

> The PR edits
> [`vendor-outage.md`](https://github.com/<owner>/<repo>/blob/<the PR branch>/plugin/skills/independent-review/vendor-outage.md#L1),
> a skill file. So `yesmerge challenge pr` ran the small-change check, which answered `not small`
> and moved the PR to tier human.

### The report of the run

Write these lines when the challenger or the small-change check moved the PR to tier human. Copy
the lines from the run's comment on the PR:

1. **Answer**: the run's answer, and what the answer means for the PR. The small-change check's
   `not small` asks for the human's yes, and for no change of the PR. Say so in the line.
2. **Each found change**: one line for each change of behavior that the report names, such as an
   agent that asks the human at an earlier step. Say then what the PR does with the change now:
   - fixed, with the link of the commit that fixed it
   - kept on purpose, with the reason and what it would cost to undo the change
   - left open, with what the human's answer decides
3. **Changed instructions**: the instructions that the PR adds to or drops from a process
   document, such as a skill, as the comment quotes them:
   - For each file that the comment names, write one line with the file's path. Say in the line
     where the dropped rules of the file stand now, such as in a module of the code.
   - Under that line, write each instruction that the comment quotes for the file, in a block
     quote below the word **Added** or **Dropped**.

### Requirements left out

Write one line for each requirement of the task's issue that the PR leaves out because the issue
or an earlier answer of the human allows the omission. Name the requirement and what allows the
omission in the same sentence.

> The PR leaves out the `--json` flag of `yesmerge board`, because your comment on
> [#45](https://github.com/<owner>/<repo>/issues/45) moved the flag to a later issue.

### What the yes also covers

Write one bold line for each database migration of the PR, and one for each command of the PR
body's section "After the merge".

- **Migration**: Name the migration files, and say whether the migration changes or deletes data
  that already exists. When the migration deletes data, give the age of the last backup.

  > **This approval also applies a production database migration: `0011_drop_case_notes.py`
  > drops `case_notes` (8,412 rows). The last backup is 9 hours old.**
- **Command**: Give the exact command, and say what the command does to data that already exists.
- **Command of the human**: In the bold line of a command that the section "After the merge"
  marks `(human)`, say that the human runs the command.
- **Plan item**: For a plan, write one bold line for each task whose plan text shows that its PR
  will match an item at `human` marked "covers it when named". The output of
  `yesmerge doctor --project .` gives this mark to each item that a yes on an issue covers only when
  the yes names the item. In the line, name the task, the item and what in the task matches the
  item. Examples are an "After the merge" command marked `(destructive)` and a secret that the code
  reads. Say that a yes on the plan's issue covers the task's PR only when the yes names the item.
  Leave out these lines while `[tiers] approve_every_pr` is true.

  > **Task R2 of the plan drops the table `case_notes` after the merge. A yes on
  > [#2144](https://github.com/<owner>/<repo>/issues/2144) covers the PR of R2 only when you name
  > item 6 of the tier-human list. Name it as in "Yes on #2144, item 6 of the tier-human list".**

### Issues that need the human

Write one line for each issue with the label `human-action` that the task filed: the link of the
issue, then what the issue needs from the human.

### Decisions I made

Write one line for each question that you answered and each choice that you made yourself, such as
a dropped proposal of the issue. In the line, give the question and your answer, or the choice and
its reason. Write one line for each other remark that the human should see, such as a test
that failed once and passed on the next run.

> Should the old flag name stay? I kept the name, because the issue asks for no rename.

### Links

Give the link of each issue that the task filed and that no other line of the message links. Write
this part only when the task filed such an issue.

## At `GATE: hold`

When you end a turn with `GATE: hold`, write these two lines directly above that line:

1. one line that quotes the human's words that asked for the hold
2. one line that says what stays as it is, such as the open PR, the branch and each job that
   still runs
