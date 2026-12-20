---
name: end-to-end-verification
description: >-
  Use at stage D of the development cycle to run the check that fits a change. Use also when
  stage G step 3, close the delivery, invokes the skill, and when you are the worker of a
  production-check issue. The skill owns which check fits which kind of change, how a check runs at
  stage D, how to judge changed records, and the production check.
---

# End-to-end verification

In every check, verify the observable result, such as the rendered page, the rows queried back,
the files written or the log lines emitted.

## Which check fits which change

Use this section at stage D and in the production check. Each block of this section names one kind
of change, with a Run line and a Check line. Run the check of each kind that fits the change.

### In any project

**A part of a visible page**, such as a filter, a link or the layout.

- Run: start the application on a free port, and open each changed page in a browser.
- Check: each changed control does what its label says. Each changed link opens the page that
  the link names. Each moved element shows in its new place and covers no other element. The
  browser console and the server log show no error.

**A pipeline stage or a script**, such as a script that fills a new column.

- Run: run the pipeline stage or the script over one day of data, or over at most 10 ids when
  its input is a list of ids.
- Check: query back each row that the run wrote, and compare the row with the values that you
  derive from the run's input. Then run the pipeline stage or the script a second time over the
  same input, and confirm that the second run changes no row.

**A schema change**, such as an added column.

- Run: apply the migration. Then run the pipeline stage or the command that reads and writes the
  changed tables.
- Check: each added or changed column has the name and the type that the migration gives. Write
  a row through that pipeline stage or command, read the row back, and confirm that the row holds
  the values written.

**An LLM prompt or an output schema**, or a skill text that an LLM reads to give a value that code
compares, for example a score scale.

- Run: run the old text and the changed text on one fixed sample of stored production inputs, such
  as the inputs of earlier runs that the database holds. Choose enough inputs that each behavior
  that the change is meant to alter shows at least once.
- Check: each output parses into the output schema. Judge the outputs as *Judging changed records*
  says, and confirm that they show that behavior.

**A deterministic rule over a corpus**, such as a text pattern, a classification heuristic or an
entity-resolution rule. The outcome of a record is the result that the rule gives the record, such
as its class.

- Run: run the old rule and the new rule over one corpus snapshot, a fixed copy of the corpus
  that a path or a date names.
- Check: count the records that each rule evaluated, the records whose outcome changed, and the
  records per outcome under each rule. Count the records that match nothing as one outcome.
  Compare the counts per outcome of the old rule with the counts of the new rule. Judge
  the changed records as *Judging changed records* says.

### In YesMerge's repository

**A step of the runner pass.**

- Run: set `YESMERGE_DB` to a new empty file. Register with `yesmerge project add` a test
  repository that only the check uses, and run one `yesmerge runner pass`.
- Check: read back each record that the step writes, such as a database row, a log line or the
  runner's note of why the runner skipped a branch. Confirm that each record holds the value that
  the changed code should write, such as the new reason in the runner's note.

**A notice.**

- Run: start a local HTTP listener on a free port. Set `YESMERGE_SLACK_WEBHOOK_URL` and
  `YESMERGE_NTFY_TOPIC_URL` to the listener's address. Send the notice through the code that the
  change touches, such as `yesmerge attention notify`.
- Check: the Slack body that the listener received holds the text that the change adds or
  changes. The ntfy body holds the start of the notice's first line.

### When no kind fits

Choose the first of these places where the change shows:

1. the page that a visitor loads
2. the command that a human or a program runs, such as the hook `yesmerge hook guard`, which
   Claude Code runs
3. the rows that a pipeline stage writes

Then run this check:

- Run: load that page, run that command, or run that pipeline stage.
- Check: the page, the output of the command or the rows that you query back show the change.

## At stage D

- **The worktree**: Run the change from the worktree, against the worktree's database. In
  YesMerge's repository, set `YESMERGE_DB` to a copy of the production database when the change
  reads rows that production holds, and to a new empty file otherwise. The block **A step of the
  runner pass** sets `YESMERGE_DB` for its own kind of change.
- **Real input**: Give the changed code its input the way production does, such as a page
  request, a row of the worktree's database or a GitHub issue.
- **The files of Claude Code**: When the check needs files under `~/.claude`, such as transcripts,
  copy them with `cp`. The Claude app refuses to open a transcript that has a second hard link.
- **A session of the Claude app**: Leave Remote Control on in a session that you started for the
  check, because turning it off waits for the human's permission.
- **The neighboring case**: Exercise one neighboring case, such as the filter beside a changed
  filter.
- **The failure path**: When the change refuses or fails on some input, exercise the failure
  path, and confirm the refusal or the error text that the change gives.
- **A production read**: Run a production read when its output shows the input or the result of
  the change. An example is a read of the form fields of a live page that the changed code fills
  in.

### Records outside the worktree's database

Follow these bullets when the check writes a record outside the worktree's database, such as a
GitHub issue or a Slack message.

- **Your own input**: Create the input of the check yourself, such as a GitHub issue that you open
  for the check.
- **The mark**: Start the title or the text of each record that you write by hand with
  `stage-D check of PR <pr>:`, where `<pr>` is the number of the PR.
- **The ids**: Write the id of each record that the changed code writes, such as an issue that the
  changed code opens, in `--detail` of `yesmerge evidence record`.
- **The cleanup**: After the check, close each GitHub issue that the check opened, and remove each
  other record that the check wrote. Leave every other record as you found it.

### Judging changed records

Follow these bullets when the check compares the records of the old code with the records of the
new code, such as the check of a rule over a corpus.

- **Each changed record**: Read the input, the old record and the new record of each record that
  changed.
- **Passing the check**: Pass the check only when each new record meets both conditions:
  1. Each value of the new record is a value that you find in its input or derive from its input.
  2. The new record keeps each correct value of its old record. A value is correct when you find
     it in the input, such as an author's name that the old record and the input both hold.
- **The fixed sample**: A fixed sample is one named list of inputs, such as a file of ids. When
  the changed code calls an LLM, run the old code and the new code on a fixed sample, and judge
  the records of that sample. When the run over every input is still running after 10 minutes,
  stop that run, and run a fixed sample in its place.

## The production check

Follow these bullets as the worker of a production-check issue. Follow them also when stage G
step 3, close the delivery, invokes this skill.

- **The result**: Look in production at the result that the Check line of each fitting kind
  names. When no kind fits, look at the result that the Check line of *When no kind fits* names.
- **Read only**: Run only the parts of a Run line or a Check line that read production, such as a
  `SELECT` query, `gh issue view` or a production read of the project. Skip each part that writes
  or needs a second run, such as the migration or the second run of a pipeline stage.
- **A record of production**: When the change shows only in a record that production writes,
  look at a record that production wrote after the delivery.

## Terms

- the worktree's database: the database that a check from the worktree uses in place of the
  production database, such as the file that `YESMERGE_DB` names in YesMerge's repository.
- production: the deployed system that `yesmerge deliver` updates, with the data that the system
  holds.
- runner pass: one run of the command `yesmerge runner pass`, which the runner runs on its
  schedule.
- notice: a desktop banner, a Slack message and a push message to the human's phone through ntfy,
  from YesMerge. A notice tells the human about a branch that the runner did not start, or about
  an item that waits for the human, such as a PR.
- pipeline stage: one step of a project's data pipeline, such as a daily job that imports rows
  into a table.
