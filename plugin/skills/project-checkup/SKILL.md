---
name: project-checkup
description: >-
  Use when the setup of a project files the checkup issue, and when you are the worker of a
  backlog issue titled "Checkup of the project". The skill owns the command that files the checkup
  issue, the measures and the dimensions of the checkup, the findings and their cap, the tier
  calibration, the decision brief of the checkup, and the filing of the human's picks.
---

# The checkup of a project

## Filing the checkup issue

File the checkup issue with the three answers of the interview:

```bash
yesmerge backlog file --title "Checkup of the project" --where "the whole project" --source "the setup of <YYYY-MM-DD>" --why "<the stage of the project>. <what hurts most today>. <the improvement work that the human accepts: none, quick wins, or a steady share>."
```

## The worker of a checkup issue

Issue c is the checkup issue. Its line **Why:** holds the three answers of the interview. Write
each fact that you cannot measure as "not measured", with the reason.

### The measures

- **Coverage**: Run `[checks] tests` of `yesmerge.toml` once in your worktree, as a long job.
  Wait for no test slot. Read the coverage of each folder from the report that the command writes,
  such as `coverage.xml`. A folder whose files no report measures has no measured coverage. A
  failed run is a finding of the dimension `tests`. Read the coverage from the report that the
  failed run still wrote, or else write coverage as not measured.
- **Complexity**: Measure the complexity with a tool that the project's toolchain already holds,
  such as `[complexity] complexipy` for Python.
- **Changes per file**: Count the commits that change each file over the whole history of the
  default branch, with `git log --name-only`.
- **Run time and flaky commands**: Read both from the trial result,
  `$(git rev-parse --git-common-dir)/yesmerge-trial.json`. A flaky command passed in one round and
  failed in the other. Report a flaky command with its recorded error, and name a flaky test only
  when that error names one. A run whose `passed` is null did not run, so its time and the
  flakiness of its command are not measured. Without the file, write in the brief that the human
  runs `yesmerge project trial .` in the project's checkout.
- **Tool versions**: Look up the current version of each tool of the toolchain on the tool's
  release page online.

### The dimensions

Read the project along these six dimensions, each by what its bullet names:

- `tests`: the coverage, the test files of `[project] test_paths`, and the flaky commands.
- `structure`: the hot spots, the size of the modules, and the cycles between folders.
- `standards gap`: the coding standard and the file of `[review] coding_standards`, on the hot
  spots only. Propose to bring code to the standard only in a hot spot.
- `instruction documents`: `README`, `CLAUDE.md`, `AGENTS.md` and the list of building blocks, for
  a contradiction or a stale text.
- `toolchain`: the run time of each command, the linters, and the tool versions.
- `reliability`: the logs and the error handling of the risky folders.

A hot spot is a file with many changes, high complexity and low coverage. A risky folder is a
folder whose failure in production costs money or data, such as payments, the writes to a
database, sign-in or deletion.

### The findings

- **Parts**: Give each finding an id `F<n>`, a title, a dimension, a kind, its evidence, its cost,
  its benefit and its one PR.
- **Kind**: A finding is a `quick win` when its one PR skips stage B and matches no item at
  `human` of the tier-human list. Every other finding is a `long run`, and so is a major upgrade
  of a tool.
- **Cap**: Keep at most five quick wins and three long runs.
- **Rank**: Rank first the findings on what hurts most today, then the findings that fit the stage
  of the project. Put the quick wins before the long runs, unless the human accepts a steady share.
- **A new linter**: Start a new linter with a baseline file, or on the changed lines only.
- **A tool update**: Offer an update of a tool as a finding.

### The tier calibration

The proposals of the tier calibration stand beside the findings and outside the cap. Give each
proposal an id `C<n>`.

- **Own item**: Propose one own item at `human` for each risky folder without tests or without
  measured coverage, such as a folder of SQL migrations or of Terraform files. Give a folder that
  meets both conditions one proposal with both reasons. Give the words and the paths of the item in
  `[tiers.human] own`.
- **`approve_every_pr`**: Recommend whether `[tiers] approve_every_pr` stays on, with the reason.
  Count a `none` in `[checks] precommit` or `[checks] coverage`, and each risky folder without
  tests, toward keeping it on.

### The brief and the pick

1. Count the quick wins and the long runs. Drop the findings of the lowest rank over the cap.
2. Write the findings file into your temporary folder, in this form, one entry per finding that
   you kept:

   ```yaml
   findings:
     - id: F1
       title: Run the flaky test of the queue in isolation
       dimension: tests
       kind: quick win
   ```

   Without a finding, write `findings: []`.
3. Invoke the `messages-to-the-human` skill, and write the decision brief. List the findings in
   their rank, each with its id and its parts, then the proposals of the tier calibration, each
   with its id. Ask the human for the ids that the human picks. End the turn with
   `GATE: decision`.
4. After the human's answer, write the findings file again from the brief, into the temporary
   folder that your system prompt names now. The session after the pick runs as a new job with a
   new temporary folder, and Claude Code refuses a write into the folder of step 2.
5. Run `yesmerge backlog picks <c> <the findings file> --picked <each picked id F<n>>`. When the
   human picked no finding, give `--picked` no id.

### Filing the picks

The tasks are the picked findings, plus one task for the accepted proposals of the tier
calibration. Start the title of each task with its ids, such as `F2:` or `C1, C3:`.
Write each temporary file of these steps, such as the text of the comment, into the temporary
folder that your system prompt names now.

1. When the human picked a finding or a proposal, post on issue c one comment with the whole text
   of each picked finding and each accepted proposal.
2. File the tasks by the bullet below that matches their number:
   - **Two or more tasks**: Invoke the `writing-design-specs` skill, and write the tasks as a task
     block under the heading `## Tasks` of a temporary file. Run
     `yesmerge backlog split <the file> --parent <c> --done-when "<each picked finding merged>"`.
     When the command refuses the task block, fix the file. After every failure, run the command
     again, because the split files no task twice.
   - **One task**: Run
     `yesmerge backlog file --title <title> --why <why> --where <where> --source <source> --parent <c>`
     for the task. Then run `yesmerge work close backlog/<c> --outcome resolved`.
   - **No task**: Run `gh issue close <c> --reason completed --comment "<why no task>"`. Then run
     `yesmerge work close backlog/<c> --outcome resolved`.
3. When `yesmerge backlog file` fails after it printed the filed issue, file no second issue. Run
   the command that the error names. When the error says that the filed issue is no sub-issue, run
   `gh issue edit <the filed issue> --parent <c>`, then `gh issue edit <c> --remove-label backlog`.
   Then run the `yesmerge work close` command of step 2.
4. End the turn with `GATE: done`.

## Terms

- checkup: the one-time read of a project after its setup, which ends with a list of findings for
  the human.
- checkup issue: the backlog issue titled `Checkup of the project`, on which a worker runs the
  checkup.
- finding: one improvement that the checkup offers, with its evidence, its cost, its benefit and
  its one PR.
- tier calibration: the proposals of own items at `human`, and the recommendation on
  `[tiers] approve_every_pr`.
- findings file: the YAML file that `yesmerge backlog picks` reads, which lists the findings of a
  brief.
