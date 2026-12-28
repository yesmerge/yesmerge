---
name: production-check-issue
description: >-
  Use at stage G when a delivered change shows only at a later scheduled run, or only at an event
  without a schedule, such as the return of a failure. Use it also when you are the worker of a
  backlog issue titled "Check the delivery of #<n> in production", where n is the number of a PR.
  The skill says when stage G closes the delivery at once, how to file the production-check issue
  or join an open one at stage G, and how the worker of that issue checks the change and closes
  the delivery.
---

# The production-check issue

## The end of the job's next run

The end of the job's next run is the start of that run plus the duration of the job's last run.

- Read the start of the next run from the job's schedule, such as a launchd plist or a crontab
  line.
- Read the duration of the last run from the job's log.
- When the job's log shows no run, take one hour as the duration.

## At stage G

1. When the change shows only at an event without a schedule, run `yesmerge complete <n>
   --observed "<what production shows now, and that the event has not come yet>"`, and skip the
   steps below. An example is a change to what the health monitor does when a failure
   returns after its issue closed.
2. Read the stage-D comment that `yesmerge evidence record` posted on PR n. When the check of that
   comment ran the changed code on production inputs, run `yesmerge complete <n> --observed "<what
   the stage-D check saw, and on which inputs>"`, and skip the steps below. Production inputs are
   the inputs that production gives the changed code, such as the real issues of the repository or
   a copy of the production database. A skipped stage D ran no code, so a PR whose stage D was
   skipped goes on to step 3.
3. List the open production-check issues with
   `gh issue list --state open --label backlog --search "in:title \"Check the delivery of\""`.
   Read the lines **Where:** and **Not before:** of each listed issue. Issue m is a listed issue
   whose check waits for the same run of the same job as the check of PR n. When no listed issue
   waits for that run, issue m does not exist.
4. File the issue with `yesmerge backlog file --title "Check the delivery of #<n> in production"
   --from-pr <n> --source "stage G of #<n>" --where "<the files, the logs and the records that show
   the change, such as the job's log and a database table>" --why "<what the change does, and what
   shows in production that the change works>" --not-before "<YYYY-MM-DD HH:MM>"`. Write in
   `--not-before` the local time of the end of the job's next run. The runner starts the worker of
   the issue after that time. When issue m exists, add `--after <m>`, so that no second worker
   starts before the worker of issue m.
5. Leave the delivery of PR n open. The worker of a production-check issue closes the delivery.

## The worker of a production-check issue

Issue m is the production-check issue.

1. Read the lines **Why:** and **Where:** and every comment of issue m. The PRs to check are PR n
   and each PR whose delivery a comment of issue m adds. Read the **Why:** of each added PR in the
   production-check issue of that PR.
2. When a scheduled job shows the change, first finish each command of "After the merge" that a
   line **Why:** names, as that line says. Then read the job's log. When the log shows no finished
   run that started after the last merge of the PRs to check and after the last of those commands:
   1. Run `yesmerge backlog not-before <m> "<YYYY-MM-DD HH:MM>"` with the end of the job's next run.
   2. End the turn with `GATE: done`. The runner starts a new worker after that time.
3. Invoke the `end-to-end-verification` skill. For each PR to check, look for the result that the
   section *The production check* of the `end-to-end-verification` skill names. Look in the places that the line **Where:** of
   the PR's production-check issue names.
4. For each PR to check, follow the bullet below that matches what you found. Here, p is the
   number of that PR. Run `yesmerge complete` and `yesmerge resolve` from the primary checkout.
   - The change works: run `yesmerge complete <p> --observed "<what you saw>"`.
   - The change does not work:
     1. File an escape issue with `yesmerge backlog file --title "<what fails>" --why "<what you
        saw in production>" --where "<the files of the change>" --source "the production check of
        #<p>" --label escape --from-pr <p>`. The command prints the number of the escape issue.
     2. Run `yesmerge resolve <p> --reason "escape #<the number of the escape issue>"`.
     3. Leave the repair to the worker of the escape issue.
   - The change shows only at an event, and the finished run did not meet the event: run
     `yesmerge complete <p> --observed "<what the run shows, and that the event has not come yet>"`.
     An example is a change to what a release does after a failed test run, when the test run passed.
   - None of the bullets above matches, because the job's log and the production records, such as
     database rows, do not show whether the change works: post what they show on the
     production-check issue of PR p. Leave the issue open.
5. When you posted at step 4, invoke the `messages-to-the-human` skill. Write a decision brief that
   names each production-check issue on which you posted, and what you would need to see to
   decide. End the turn with `GATE: decision`.
   Otherwise, end the turn with `GATE: done`.

## Terms

- production-check issue: a backlog issue whose worker checks that the change of one merged PR
  works in production. Stage G files one for a change that only the next run of a scheduled job
  shows, such as a change to the weekly health report. The runner files one itself for a delivery
  that is still open 24 hours after its merge. Its title is
  `Check the delivery of #<n> in production`, where n is the number of the PR.
- the job: the scheduled job whose run shows the change of PR n, such as a launchd job or a cron
  job.
